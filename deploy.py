#!/usr/bin/env python3
"""
multi-folder-domain — root provisioning and deployment script.

One persistent EC2 instance. Every folder runs in its own Docker container.
Caddy sits in front, terminates TLS, and routes each domain to its container.

Design notes
------------
STATE     AWS itself is the state store. The server is found by its tag
          (Name=multi-folder-domain-server). No state file, nothing to commit
          back, nothing to drift. Every run is idempotent.

ACCESS    No inbound SSH is required. Files and commands reach the instance
          through AWS Systems Manager, which is an outbound connection from
          the instance. Port 22 only opens if ADMIN_CIDR is set, and then only
          to that one address.

CONTAINERS  The script generates a docker-compose file from the folder
          manifests and runs it with --remove-orphans. That one flag is what
          makes deleting a folder actually delete its container.

CADDY     The Caddyfile is REGENERATED in full every run, never appended to.
          Appending drifts; regenerating cannot.

ROLLBACK  The previous release stays on disk as /srv/mfd.prev. If a deploy
          fails its health check, the script puts the old one back by itself.

Usage
-----
  python deploy.py                 provision + deploy
  python deploy.py --plan          show what would change, change nothing
  python deploy.py --status        what is running right now
  python deploy.py --logs FOLDER   last 100 log lines from one container
  python deploy.py --rollback      put the previous release back
  python deploy.py --destroy       terminate the instance, release the IP
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import time
from pathlib import Path
from typing import Any, NoReturn

import boto3
from botocore.exceptions import ClientError

# ----------------------------------------------------------------------------
# Configuration — every default can be overridden by an environment variable.
# ----------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent


def _load_config() -> dict[str, Any]:
    """config.json sits next to this script and is committed with the code.

    It replaces GitHub repository variables entirely: edit it, commit it, done.
    An environment variable of the same name in CAPITALS still wins, so a
    one-off local run can override anything without touching the file.
    """
    path = ROOT / "config.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        print(f"\nERROR: config.json is not valid JSON: {exc}", file=sys.stderr)
        raise SystemExit(1)
    if not isinstance(data, dict):
        print("\nERROR: config.json must contain a JSON object.", file=sys.stderr)
        raise SystemExit(1)
    return data


CONFIG = _load_config()
TRUTHY = {"1", "true", "yes", "on"}


def setting(key: str, default: Any = "") -> Any:
    """Environment variable, then config.json, then the built-in default."""
    env = os.environ.get(key.upper())
    if env is not None and env.strip() != "":
        return env.strip()
    value = CONFIG.get(key, default)
    return value


def flag(key: str, default: bool = False) -> bool:
    value = setting(key, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in TRUTHY


def number(key: str, default: int) -> int:
    try:
        return int(setting(key, default))
    except (TypeError, ValueError):
        print(
            f"\nERROR: '{key}' in config.json must be a whole number, got "
            f"{setting(key, default)!r}.",
            file=sys.stderr,
        )
        raise SystemExit(1)


REGION = str(setting("region", os.environ.get("AWS_REGION", "us-east-1")))
PROJECT = str(setting("project_name", "multi-folder-domain"))
SERVER_TAG = str(setting("server_tag", f"{PROJECT}-server"))
INSTANCE_TYPE = str(setting("instance_type", "t3.micro"))
DISK_GB = number("disk_gb", 20)          # Docker images need the room.
ADMIN_CIDR = str(setting("admin_cidr", "")).strip()
ACME_EMAIL = str(setting("acme_email", "")).strip()
# Only needed to override the name. Left empty, the bucket is named
# after the project and this account, created when it is first needed,
# and ignored entirely while the payload still fits inline.
PAYLOAD_BUCKET = str(setting("payload_bucket", "")).strip()
SSH_KEY_NAME = str(setting("ssh_key_name", "")).strip()

# Let's Encrypt staging. Certificates are untrusted by browsers but the rate
# limits are enormous. Leave this ON until the whole pipeline works, or one bad
# afternoon of retries can lock the real certificates out for a week.
if PAYLOAD_BUCKET and not BUCKET_RE.match(PAYLOAD_BUCKET):
    fail(f"payload_bucket '{PAYLOAD_BUCKET}' is not a valid bucket name.")

ACME_STAGING = flag("acme_staging", True)

# Route 53. Off by default, because it writes to DNS.
MANAGE_DNS = flag("manage_dns", False)

# A folder with a real mistake in it (typo'd hostname, broken JSON, two folders
# claiming one domain) marks the run as failed so it doesn't go unnoticed. A
# folder that simply has no domain yet never does. Set this to false to make
# even the real mistakes warnings only.
FAIL_ON_SKIPPED = flag("fail_on_skipped", True)

# The off switch. When true, every run stops the instance instead of deploying
# — and does nothing at all if it is already stopped. Stopping is not deleting:
# the disk, the Elastic IP and everything on them survive, and a start brings
# the sites back on their own.
SERVER_OFF = flag("server_off", False)

SG_NAME = f"{PROJECT}-sg"
ROLE_NAME = f"{PROJECT}-ec2-role"
PROFILE_NAME = f"{PROJECT}-ec2-profile"
APP_DIR = "/srv/mfd"
PREV_DIR = "/srv/mfd.prev"
MAX_PAYLOAD_BYTES = 60_000

UBUNTU_SSM_PARAM = (
    "/aws/service/canonical/ubuntu/server/24.04/stable/current/"
    "amd64/hvm/ebs-gp3/ami-id"
)

HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+$"
)
FOLDER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,38}$")
# S3 bucket names: 3-63 characters, lowercase, digits, dots and dashes.
# Checked for shape only -- whether it exists is the app's business.
BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
# An absolute container path for a folder that needs to keep a file across
# deploys. Deliberately narrow: this string ends up in a compose file and
# in a volume mount, so no spaces, no quotes, no shell metacharacters.
# A variable NAME, optionally ending in * to mean "every secret that
# starts with this". The prefix must be long enough to be deliberate,
# so "*" or "S*" cannot sweep in credentials that are nothing to do
# with this folder.
SECRET_RE = re.compile(r"^[A-Z][A-Z0-9_]{3,63}\*?$")
# Never handed to a container, whatever a pattern matches.
NEVER_FORWARD = {"GITHUB_TOKEN", "AWS_ACCESS_KEY", "AWS_ACCESS_KEY_ID",
                 "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
                 "ALL_SECRETS"}


def forwardable(name: str) -> bool:
    """GitHub spells github_token in lower case, so compare without case."""
    return name.upper() not in NEVER_FORWARD
VOLUME_RE = re.compile(r"^/[A-Za-z0-9._/-]{1,100}$")
SKIP_DIRS = {"scripts", "__pycache__", "node_modules", ".git", ".github"}

ec2 = boto3.client("ec2", region_name=REGION)
iam = boto3.client("iam", region_name=REGION)
ssm = boto3.client("ssm", region_name=REGION)
route53 = boto3.client("route53")
s3 = boto3.client("s3", region_name=REGION)
sts = boto3.client("sts", region_name=REGION)


def log(msg: str) -> None:
    print(f"  {msg}", flush=True)


def step(msg: str) -> None:
    print(f"\n==> {msg}", flush=True)


def fail(msg: str) -> NoReturn:
    print(f"\nERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


# ----------------------------------------------------------------------------
# 1. Discover the folders
# ----------------------------------------------------------------------------

DEFAULT_DOCKERFILE = """# Generated by deploy.py because this folder has no Dockerfile of its own.
# Write your own Dockerfile here and it will be used instead, untouched.
FROM nginx:1.27-alpine
COPY . /usr/share/nginx/html
RUN rm -f /usr/share/nginx/html/site.json /usr/share/nginx/html/Dockerfile
EXPOSE 80
"""


def load_sites() -> tuple[list[dict[str, Any]], list[tuple[str, str, str]]]:
    """Any directory holding a site.json is a site. That is the whole rule.

    A folder that isn't ready — no domain yet, a typo, no index.html — is
    SKIPPED, not fatal. One half-written folder must never stop the other
    sites from deploying; that is the same isolation Caddy gets by not
    depending on every container being healthy.

    A folder with NO site.json isn't a site at all — it is invisible here and
    never mentioned. Notes, drafts, scratch directories: all ignored.

    A folder that HAS a site.json is sorted into one of three outcomes:

      deployed  — everything it needs is there
      notready  — no domain set yet. A draft. Mentioned once, quietly,
                  and the run still passes.
      broken    — a typo, bad JSON, a clash. Something you meant to work
                  and doesn't. Listed loudly, and the run goes red unless
                  config.json sets "fail_on_skipped": false.

    Returns (good sites, problems) where each problem is
    (folder, reason, "notready" | "broken").
    """
    sites: list[dict[str, Any]] = []
    problems: list[tuple[str, str, str]] = []

    for manifest in sorted(ROOT.glob("*/site.json")):
        folder = manifest.parent
        name = folder.name
        if name.startswith(".") or name in SKIP_DIRS:
            continue

        if not FOLDER_RE.match(name):
            problems.append((name, "folder name can't be a container name — use "
                                   "lowercase letters, numbers, dashes, underscores", "broken"))
            continue

        try:
            data = json.loads(manifest.read_text())
        except json.JSONDecodeError as exc:
            problems.append((name, f"site.json is not valid JSON: {exc}", "broken"))
            continue
        if not isinstance(data, dict):
            problems.append((name, "site.json must contain a JSON object", "broken"))
            continue

        domain = str(data.get("domain", "")).strip().lower()
        if not domain:
            problems.append((name, "no domain set yet — ignored", "notready"))
            continue
        if not HOSTNAME_RE.match(domain):
            problems.append((name, f"'{domain}' is not a valid hostname", "broken"))
            continue

        raw_aliases = data.get("aliases", [])
        if not isinstance(raw_aliases, list):
            problems.append((name, "'aliases' must be a list", "broken"))
            continue
        aliases = [str(a).strip().lower() for a in raw_aliases if str(a).strip()]
        bad_alias = next((a for a in aliases if not HOSTNAME_RE.match(a)), None)
        if bad_alias:
            problems.append((name, f"alias '{bad_alias}' is not a valid hostname", "broken"))
            continue

        try:
            port = int(data.get("port", 80))
            if not 1 <= port <= 65535:
                raise ValueError
        except (TypeError, ValueError):
            problems.append((name, f"port {data.get('port')!r} is not a number between 1 and 65535", "broken"))
            continue

        # Optional. A folder that needs to keep something puts it in a
        # bucket rather than on the disk, so a rebuilt container loses
        # nothing. A typo is caught here instead of deploying a
        # container pointed at a bucket that does not exist.
        bucket = str(data.get("s3BucketName", "")).strip()
        if bucket and not BUCKET_RE.match(bucket):
            problems.append((name, f"s3BucketName '{bucket}' is not a valid "
                                   "bucket name", "broken"))
            continue

        # Optional. A folder that must keep something ACROSS DEPLOYS — a
        # counter, a ledger, anything that would be wrong if it reset —
        # names a path here and gets a named Docker volume mounted there.
        # Without this a file written by the container lives in its
        # writable layer, and `docker compose up --build` throws that away
        # every single deploy.
        data_dir = str(data.get("dataDir", "")).strip()
        if data_dir:
            if not VOLUME_RE.match(data_dir) or ".." in data_dir or data_dir == "/":
                problems.append((name, f"dataDir '{data_dir}' must be an absolute "
                                       "path like /data, with no '..' in it", "broken"))
                continue

        # Optional. Names of environment variables this folder needs at
        # RUN time and that must not be in the repository — an SMTP
        # password, say. The NAMES live in site.json; the VALUES come from
        # this process's environment, which in CI is the repository
        # secrets. Nothing secret is ever committed or printed.
        secret_env = data.get("secretEnv", [])
        if not isinstance(secret_env, list) or not all(
                isinstance(v, str) for v in secret_env):
            problems.append((name, "secretEnv must be a list of variable names",
                             "broken"))
            continue
        secret_env = [v.strip() for v in secret_env if v.strip()]
        bad = [v for v in secret_env if not SECRET_RE.match(v)]
        if bad:
            problems.append((name, f"secretEnv {bad} must be variable NAMES "
                                   "like SMTP_PASSWORD_MAIL, or a prefix like "
                                   "SMTP_PASSWORD_*, never a value",
                             "broken"))
            continue

        # Optional. Puts HTTP basic auth in front of the whole site.
        # The USER NAME lives here; the bcrypt hash never does — it is
        # the name of an environment variable, resolved at deploy time
        # from the repository secrets, exactly like secretEnv. A site
        # that asks for auth and cannot get the hash fails the deploy
        # rather than going up unprotected.
        auth_user = str(data.get("basicAuthUser", "")).strip()
        auth_env = str(data.get("basicAuthHashEnv", "")).strip()
        if auth_user and not auth_env:
            problems.append((name, "basicAuthUser is set but "
                                   "basicAuthHashEnv is not — the password "
                                   "hash must come from a secret, not from "
                                   "site.json", "broken"))
            continue
        if auth_env and not SECRET_RE.match(auth_env):
            problems.append((name, f"basicAuthHashEnv '{auth_env}' must be a "
                                   "variable NAME like SENDER_PASSWORD_HASH, "
                                   "never the hash itself", "broken"))
            continue

        has_dockerfile = (folder / "Dockerfile").exists()
        if not has_dockerfile and not (folder / "index.html").exists():
            problems.append((name, "no index.html and no Dockerfile — needs one or the other", "broken"))
            continue

        sites.append(
            {
                "folder": name,
                "path": folder,
                "domain": domain,
                "aliases": aliases,
                "port": port,
                "s3_bucket": bucket,
                "data_dir": data_dir,
                "secret_env": secret_env,
                "auth_user": auth_user,
                "auth_env": auth_env,
                "own_dockerfile": has_dockerfile,
            }
        )

    # A domain claimed twice is genuinely ambiguous — there is no way to know
    # which folder should win, and guessing would silently serve the wrong
    # site. Both are dropped, so that domain goes down loudly rather than
    # serving something unpredictable. The other folders still deploy.
    claimed: dict[str, list[str]] = {}
    for site in sites:
        for host in [site["domain"], *site["aliases"]]:
            claimed.setdefault(host, []).append(site["folder"])

    conflicted = {f for host, folders in claimed.items() if len(folders) > 1 for f in folders}
    for host, folders in sorted(claimed.items()):
        if len(folders) > 1:
            for f in sorted(set(folders)):
                problems.append((f, f"'{host}' is claimed by {' and '.join(sorted(set(folders)))} "
                                    "— all of them skipped, since there is no way to pick one", "broken"))
    sites = [s for s in sites if s["folder"] not in conflicted]

    if not sites:
        for folder, why, _ in problems:
            log(f"{folder}: {why}")
        fail(
            "No deployable folders. Every folder with a site.json has a problem, "
            "or there are none at all — so there is nothing to deploy and the "
            "server was left exactly as it was."
        )

    return sites, problems


# ----------------------------------------------------------------------------
# 2. Generated config
# ----------------------------------------------------------------------------

def build_caddyfile(sites: list[dict[str, Any]],
                    redact: bool = False) -> str:
    globals_: list[str] = []
    if ACME_EMAIL:
        globals_.append(f"\temail {ACME_EMAIL}")
    if ACME_STAGING:
        globals_.append("\tacme_ca https://acme-staging-v02.api.letsencrypt.org/directory")

    # An empty global block is a parse error in Caddy, so only emit it when
    # there is something to put inside it.
    lines: list[str] = ["{", *globals_, "}", ""] if globals_ else []

    lines += [
        "# GENERATED BY deploy.py — do not edit on the server.",
        "# Every deploy rewrites this file from the folders' site.json files.",
        "",
    ]

    for site in sites:
        hosts = ", ".join([site["domain"], *site["aliases"]])
        auth: list[str] = []
        if site.get("auth_user"):
            value = (known_secrets().get(site["auth_env"], "")
                     or os.environ.get(site["auth_env"], "")).strip()
            if not value:
                raise SystemExit(
                    f"{site['folder']}: basicAuthHashEnv names "
                    f"{site['auth_env']}, but that is not set. Generate a "
                    "hash with:\n"
                    "  docker run --rm caddy:2-alpine caddy hash-password "
                    "--plaintext 'your password'\n"
                    f"then add it as the repository secret "
                    f"{site['auth_env']}.")
            if not value.startswith("$2"):
                raise SystemExit(
                    f"{site['folder']}: {site['auth_env']} does not look "
                    "like a bcrypt hash (it should start with $2). Caddy "
                    "needs the hash, not the password itself.")
            shown = "REDACTED" if redact else value
            auth = ["\tbasic_auth {",
                    f"\t\t{site['auth_user']} {shown}",
                    "\t}"]
        lines += [
            f"{hosts} {{",
            *auth,
            f"\treverse_proxy {site['folder']}:{site['port']}",
            "\tencode zstd gzip",
            "\theader {",
            '\t\tStrict-Transport-Security "max-age=31536000; includeSubDomains"',
            "\t\tX-Content-Type-Options nosniff",
            "\t\tReferrer-Policy strict-origin-when-cross-origin",
            "\t}",
            "}",
            "",
        ]

    # A hostname pointed here but not configured gets a flat 404, rather than
    # being quietly served whichever site happens to be first.
    lines += [":80, :443 {", "\trespond 404", "}", ""]
    return "\n".join(lines)


def build_compose(sites: list[dict[str, Any]], caddyfile: str = "") -> str:
    # The Caddyfile reaches the container as a bind mount, and Compose decides
    # whether to recreate a container by comparing SERVICE DEFINITIONS, not the
    # contents of mounted files. So a Caddyfile-only change is invisible to it
    # and the old config keeps running — silently, with everything reporting
    # healthy.
    #
    # Stamping the file's hash into the service definition makes the change
    # visible to Compose, which then recreates the container by itself. This
    # does not depend on the admin API, on `caddy reload` succeeding, or on
    # anything else working.
    caddy_sha = hashlib.sha256(caddyfile.encode()).hexdigest()[:16]

    lines = [
        "# GENERATED BY deploy.py — do not edit on the server.",
        "name: mfd",
        "",
        "networks:",
        "  mfd-net:",
        "    driver: bridge",
        "",
        "volumes:",
        "  caddy_data:",
        "  caddy_config:",
        # A named volume per folder that asked for one. Named rather than a
        # bind mount: `up --build` replaces the container, and only a named
        # volume outlives that.
        *[f"  mfd_{s['folder']}_data:" for s in sites if s.get("data_dir")],
        "",
        "services:",
        "  caddy:",
        "    image: caddy:2-alpine",
        "    container_name: mfd-caddy",
        "    restart: unless-stopped",
        "    ports:",
        '      - "80:80"',
        '      - "443:443"',
        '      - "443:443/udp"',
        "    volumes:",
        "      - ./Caddyfile:/etc/caddy/Caddyfile:ro",
        "      - caddy_data:/data",
        "      - caddy_config:/config",
        "    environment:",
        f"      CADDYFILE_SHA: \"{caddy_sha}\"",
        "    networks: [mfd-net]",
        # Deliberately NO depends_on. If Caddy waited for every folder to be
        # healthy, one bad Dockerfile would stop the proxy starting and take
        # every other site down with it. Caddy starts regardless; a broken
        # backend returns 502 for its own domain and nothing else.
        "",
    ]

    for site in sites:
        name = site["folder"]
        port = site["port"]
        # The bucket name and the data path are not secret. Anything
        # listed in secretEnv is referenced by name only — "${VAR:?...}"
        # makes compose read it from the .env file beside this one and
        # refuse to start if it is missing, so the value never appears in
        # docker-compose.yml, in the deploy log, or in a dry run.
        env: list[str] = []
        if site.get("s3_bucket"):
            env.append(f'      S3_BUCKET: "{site["s3_bucket"]}"')
        if site.get("data_dir"):
            env.append(f'      DATA_DIR: "{site["data_dir"]}"')
        for var in secrets_for_site(site):
            env.append(f'      {var}_B64: "${{{var}_B64:?{var} is not set — '
                       f'add it to the repository secrets}}"')
        lines += [
            f"  {name}:",
            "    build:",
            f"      context: ./{name}",
            f"    image: mfd/{name}:latest",
            f"    container_name: mfd-{name}",
            "    restart: unless-stopped",
            "    networks: [mfd-net]",
            "    expose:",
            f'      - "{port}"',
            *(["    environment:", *env] if env else []),
            *(["    volumes:",
               f'      - mfd_{name}_data:{site["data_dir"]}']
              if site.get("data_dir") else []),
            "    healthcheck:",
            f'      test: ["CMD-SHELL", "wget -qO- http://127.0.0.1:{port}/ >/dev/null 2>&1 || exit 1"]',
            "      interval: 20s",
            "      timeout: 5s",
            "      retries: 5",
            "      start_period: 20s",
            "    logging:",
            "      driver: json-file",
            "      options:",
            '        max-size: "10m"',
            '        max-file: "3"',
            "",
        ]

    return "\n".join(lines)


# ----------------------------------------------------------------------------
# 3. Networking
# ----------------------------------------------------------------------------

def default_vpc_id() -> str:
    vpcs = ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}])["Vpcs"]
    if not vpcs:
        fail("No default VPC in this region. Create one, or set a VPC id in the script.")
    return vpcs[0]["VpcId"]


def ensure_security_group(plan: bool) -> str:
    step("Security group")
    vpc_id = default_vpc_id()
    found = ec2.describe_security_groups(
        Filters=[
            {"Name": "group-name", "Values": [SG_NAME]},
            {"Name": "vpc-id", "Values": [vpc_id]},
        ]
    )["SecurityGroups"]

    if found:
        sg_id = found[0]["GroupId"]
        log(f"reusing {SG_NAME} ({sg_id})")
    elif plan:
        log(f"would create {SG_NAME}")
        return "sg-PLANNED"
    else:
        sg_id = ec2.create_security_group(
            GroupName=SG_NAME,
            Description=f"{PROJECT}: web traffic in, SSM out",
            VpcId=vpc_id,
        )["GroupId"]
        ec2.create_tags(Resources=[sg_id], Tags=[{"Key": "Project", "Value": PROJECT}])
        log(f"created {SG_NAME} ({sg_id})")

    wanted = [
        ("tcp", 80, 80, "0.0.0.0/0", "HTTP, redirected to HTTPS by Caddy"),
        ("tcp", 443, 443, "0.0.0.0/0", "HTTPS"),
        ("udp", 443, 443, "0.0.0.0/0", "HTTP/3"),
    ]
    if ADMIN_CIDR:
        if not ADMIN_CIDR.endswith("/32"):
            fail(
                f"ADMIN_CIDR is '{ADMIN_CIDR}'. SSH opens to one address only, so "
                "this must end in /32."
            )
        wanted.append(("tcp", 22, 22, ADMIN_CIDR, "SSH, admin only"))
    else:
        log("no ADMIN_CIDR set — port 22 stays shut. Admin access is via SSM.")

    for proto, lo, hi, cidr, desc in wanted:
        if plan:
            log(f"would ensure {proto}/{lo} from {cidr}")
            continue
        try:
            ec2.authorize_security_group_ingress(
                GroupId=sg_id,
                IpPermissions=[
                    {
                        "IpProtocol": proto,
                        "FromPort": lo,
                        "ToPort": hi,
                        "IpRanges": [{"CidrIp": cidr, "Description": desc}],
                    }
                ],
            )
            log(f"opened {proto}/{lo} from {cidr}")
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "InvalidPermission.Duplicate":
                log(f"{proto}/{lo} from {cidr} already open")
            else:
                raise

    return sg_id


# ----------------------------------------------------------------------------
# 4. IAM
# ----------------------------------------------------------------------------

TRUST_POLICY = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Principal": {"Service": "ec2.amazonaws.com"},
            "Action": "sts:AssumeRole",
        }
    ],
}


def ensure_instance_profile(plan: bool) -> str:
    step("IAM role and instance profile")
    try:
        iam.get_role(RoleName=ROLE_NAME)
        log(f"reusing role {ROLE_NAME}")
    except iam.exceptions.NoSuchEntityException:
        if plan:
            log(f"would create role {ROLE_NAME}")
            return PROFILE_NAME
        iam.create_role(
            RoleName=ROLE_NAME,
            AssumeRolePolicyDocument=json.dumps(TRUST_POLICY),
            Description=f"{PROJECT}: lets the instance be managed by SSM",
            Tags=[{"Key": "Project", "Value": PROJECT}],
        )
        log(f"created role {ROLE_NAME}")

    if not plan:
        iam.attach_role_policy(
            RoleName=ROLE_NAME,
            PolicyArn="arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore",
        )

    try:
        iam.get_instance_profile(InstanceProfileName=PROFILE_NAME)
        log(f"reusing instance profile {PROFILE_NAME}")
    except iam.exceptions.NoSuchEntityException:
        if plan:
            log(f"would create instance profile {PROFILE_NAME}")
            return PROFILE_NAME
        iam.create_instance_profile(InstanceProfileName=PROFILE_NAME)
        log(f"created instance profile {PROFILE_NAME}")
        time.sleep(10)  # IAM is eventually consistent; EC2 rejects it if we rush.

    if not plan:
        profile = iam.get_instance_profile(InstanceProfileName=PROFILE_NAME)
        if ROLE_NAME not in [r["RoleName"] for r in profile["InstanceProfile"]["Roles"]]:
            iam.add_role_to_instance_profile(
                InstanceProfileName=PROFILE_NAME, RoleName=ROLE_NAME
            )
            log("attached role to instance profile")
            time.sleep(10)

    return PROFILE_NAME


# ----------------------------------------------------------------------------
# 5. The instance
# ----------------------------------------------------------------------------

USER_DATA = f"""#!/bin/bash
set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive

snap install amazon-ssm-agent --classic || true
snap start amazon-ssm-agent || true

apt-get update -y
apt-get install -y ca-certificates curl gnupg

# Docker, from the official repository.
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update -y
apt-get install -y docker-ce docker-ce-cli containerd.io \
  docker-buildx-plugin docker-compose-plugin

systemctl enable --now docker
mkdir -p {APP_DIR}

# A small swap file. A t3.micro has 1 GB of RAM and image builds will
# otherwise be killed by the kernel partway through.
if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# Keep old images from filling the disk.
cat > /etc/cron.weekly/docker-prune <<'CRON'
#!/bin/sh
docker image prune -af --filter "until=168h" >/dev/null 2>&1 || true
docker builder prune -af --filter "until=168h" >/dev/null 2>&1 || true
CRON
chmod +x /etc/cron.weekly/docker-prune

touch /var/lib/cloud/instance/{PROJECT}-bootstrapped
"""


def find_instance() -> dict[str, Any] | None:
    res = ec2.describe_instances(
        Filters=[
            {"Name": "tag:Name", "Values": [SERVER_TAG]},
            {
                "Name": "instance-state-name",
                "Values": ["pending", "running", "stopping", "stopped"],
            },
        ]
    )
    for reservation in res["Reservations"]:
        for inst in reservation["Instances"]:
            return inst
    return None


def require_instance() -> dict[str, Any]:
    inst = find_instance()
    if not inst:
        fail(f"No instance tagged Name={SERVER_TAG}. Run a deploy first.")
    return inst


def latest_ubuntu_ami() -> str:
    try:
        return ssm.get_parameter(Name=UBUNTU_SSM_PARAM)["Parameter"]["Value"]
    except ClientError as exc:
        fail(f"Could not read the Ubuntu AMI id from SSM public parameters: {exc}")


def ensure_instance(sg_id: str, profile_name: str, plan: bool) -> dict[str, Any]:
    step("EC2 instance")
    inst = find_instance()

    if inst and inst["State"]["Name"] == "stopped":
        if plan:
            log(f"would start stopped instance {inst['InstanceId']}")
            return inst
        log(f"{inst['InstanceId']} is stopped — starting it")
        ec2.start_instances(InstanceIds=[inst["InstanceId"]])
        ec2.get_waiter("instance_running").wait(InstanceIds=[inst["InstanceId"]])
        inst = find_instance()

    if inst:
        log(f"reusing {inst['InstanceId']} ({inst['State']['Name']}) — not creating another")
        return inst

    if plan:
        log(f"would launch a {INSTANCE_TYPE} tagged Name={SERVER_TAG}")
        return {"InstanceId": "i-PLANNED"}

    ami = latest_ubuntu_ami()
    log(f"launching {INSTANCE_TYPE} from {ami}")

    kwargs: dict[str, Any] = {
        "ImageId": ami,
        "InstanceType": INSTANCE_TYPE,
        "MinCount": 1,
        "MaxCount": 1,
        "SecurityGroupIds": [sg_id],
        "IamInstanceProfile": {"Name": profile_name},
        "UserData": USER_DATA,
        "MetadataOptions": {"HttpTokens": "required",
                            "HttpPutResponseHopLimit": 2},  # IMDSv2 only
        "BlockDeviceMappings": [
            {
                "DeviceName": "/dev/sda1",
                "Ebs": {
                    "VolumeSize": DISK_GB,
                    "VolumeType": "gp3",
                    "DeleteOnTermination": True,
                    "Encrypted": True,
                },
            }
        ],
        "TagSpecifications": [
            {
                "ResourceType": "instance",
                "Tags": [
                    {"Key": "Name", "Value": SERVER_TAG},
                    {"Key": "Project", "Value": PROJECT},
                ],
            }
        ],
    }
    if SSH_KEY_NAME:
        kwargs["KeyName"] = SSH_KEY_NAME

    instance_id = ec2.run_instances(**kwargs)["Instances"][0]["InstanceId"]
    log(f"waiting for {instance_id} to reach running")
    ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id])
    return find_instance()


# ----------------------------------------------------------------------------
# 6. Elastic IP
# ----------------------------------------------------------------------------

def ensure_container_credentials(instance_id: str, plan: bool) -> None:
    """Let a container read the instance role.

    A container is one network hop further out than the host. The metadata
    hop limit defaults to 1, which lets the HOST read the role while a
    CONTAINER cannot -- so the role looks right in the console and every
    AWS call from inside a container fails anyway.

    Raising it to 2 takes effect at once and needs no restart. Only called
    when a folder actually names a bucket.
    """
    step("Metadata access for containers")
    try:
        opts = ec2.describe_instances(InstanceIds=[instance_id])[
            "Reservations"][0]["Instances"][0].get("MetadataOptions", {})
    except (ClientError, IndexError, KeyError):
        log("could not read the metadata options — leaving them alone")
        return
    hops = int(opts.get("HttpPutResponseHopLimit", 1) or 1)
    if hops >= 2:
        log(f"hop limit is {hops} — a container can reach the instance role")
        return
    if plan:
        log(f"would raise the metadata hop limit from {hops} to 2")
        return
    try:
        ec2.modify_instance_metadata_options(
            InstanceId=instance_id,
            HttpPutResponseHopLimit=2,
            HttpTokens="required",
        )
        log(f"raised the metadata hop limit from {hops} to 2")
    except ClientError as exc:
        log(f"could not raise it ({exc.response['Error']['Code']}) — the sender")
        log("will not be able to read the bucket until this is 2")


def ensure_elastic_ip(instance_id: str, plan: bool) -> str:
    step("Elastic IP")
    addrs = ec2.describe_addresses(
        Filters=[{"Name": "tag:Project", "Values": [PROJECT]}]
    )["Addresses"]

    if addrs:
        addr = addrs[0]
        if addr.get("InstanceId") == instance_id:
            log(f"{addr['PublicIp']} already attached")
            return addr["PublicIp"]
        if plan:
            log(f"would attach existing {addr['PublicIp']}")
            return addr["PublicIp"]
        ec2.associate_address(AllocationId=addr["AllocationId"], InstanceId=instance_id)
        log(f"attached {addr['PublicIp']}")
        return addr["PublicIp"]

    if plan:
        log("would allocate a new Elastic IP")
        return "0.0.0.0"

    alloc = ec2.allocate_address(
        Domain="vpc",
        TagSpecifications=[
            {
                "ResourceType": "elastic-ip",
                "Tags": [
                    {"Key": "Project", "Value": PROJECT},
                    {"Key": "Name", "Value": f"{PROJECT}-eip"},
                ],
            }
        ],
    )
    ec2.associate_address(AllocationId=alloc["AllocationId"], InstanceId=instance_id)
    log(f"allocated and attached {alloc['PublicIp']}")
    return alloc["PublicIp"]


# ----------------------------------------------------------------------------
# 7. DNS (optional — only runs when MANAGE_DNS is on)
# ----------------------------------------------------------------------------

def hosted_zones() -> list[dict[str, str]]:
    zones: list[dict[str, str]] = []
    paginator = route53.get_paginator("list_hosted_zones")
    for page in paginator.paginate():
        for zone in page["HostedZones"]:
            if zone.get("Config", {}).get("PrivateZone"):
                continue
            zones.append({"id": zone["Id"].split("/")[-1], "name": zone["Name"].rstrip(".")})
    return zones


def zone_for(domain: str, zones: list[dict[str, str]]) -> dict[str, str] | None:
    """Longest matching suffix wins, so sub.example.com prefers a sub zone."""
    matches = [z for z in zones if domain == z["name"] or domain.endswith("." + z["name"])]
    return max(matches, key=lambda z: len(z["name"])) if matches else None


def sync_dns(sites: list[dict[str, Any]], public_ip: str, plan: bool) -> list[str]:
    """Returns the list of names it could NOT handle, so they can be printed."""
    step("DNS (Route 53)")
    unmanaged: list[str] = []

    try:
        zones = hosted_zones()
    except ClientError as exc:
        log(f"could not list hosted zones ({exc.response['Error']['Code']}) — skipping")
        return [n for s in sites for n in [s["domain"], *s["aliases"]]]

    if not zones:
        log("no public hosted zones in this account")
        return [n for s in sites for n in [s["domain"], *s["aliases"]]]

    for site in sites:
        for name in [site["domain"], *site["aliases"]]:
            zone = zone_for(name, zones)
            if not zone:
                unmanaged.append(name)
                continue
            if plan:
                log(f"would set {name} A {public_ip} in zone {zone['name']}")
                continue
            route53.change_resource_record_sets(
                HostedZoneId=zone["id"],
                ChangeBatch={
                    "Comment": f"{PROJECT} deploy",
                    "Changes": [
                        {
                            "Action": "UPSERT",
                            "ResourceRecordSet": {
                                "Name": name,
                                "Type": "A",
                                "TTL": 300,
                                "ResourceRecords": [{"Value": public_ip}],
                            },
                        }
                    ],
                },
            )
            log(f"{name} -> {public_ip} (zone {zone['name']})")

    if unmanaged:
        log(f"{len(unmanaged)} name(s) are not in Route 53 — you'll set those by hand")
    return unmanaged


# ----------------------------------------------------------------------------
# 8. Shipping it — SSM, no SSH
# ----------------------------------------------------------------------------

def build_payload(sites: list[dict[str, Any]], caddyfile: str, compose: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:

        def add_text(name: str, text: str) -> None:
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))

        for site in sites:
            for path in sorted(site["path"].rglob("*")):
                if path.is_dir():
                    continue
                rel = path.relative_to(ROOT)
                if any(part.startswith(".") for part in rel.parts):
                    continue
                if any(part in SKIP_DIRS for part in rel.parts):
                    continue
                tar.add(path, arcname=str(rel))
            if not site["own_dockerfile"]:
                add_text(f"{site['folder']}/Dockerfile", DEFAULT_DOCKERFILE)

        add_text("Caddyfile", caddyfile)
        add_text("docker-compose.yml", compose)
        if any(s.get("secret_env") for s in sites):
            # 0600: readable by root, which is what runs docker compose,
            # and by nobody else who gets a shell on the box.
            data = secret_env_file(sites).encode()
            info = tarfile.TarInfo(".env")
            info.size = len(data)
            info.mode = 0o600
            tar.addfile(info, io.BytesIO(data))

    return buf.getvalue()


def workflow_secrets() -> dict[str, str]:
    """Every secret this run can see, by name.

    GitHub does not put secrets into the environment by itself — each one
    has to be named in the workflow. That is a second place to remember a
    name, and a name remembered in two places is a name that will one day
    disagree with itself. So the workflow forwards the whole set once, as
    JSON, and nothing in it ever needs editing again when a mailbox is
    added.

    Values are never logged or printed. Names are, because a list of names
    is exactly what you need to see when one does not match.
    """
    blob = os.environ.get("ALL_SECRETS", "").strip()
    if not blob:
        return {}
    try:
        data = json.loads(blob)
    except json.JSONDecodeError as exc:
        fail(f"ALL_SECRETS is not valid JSON ({exc.msg}). It should be "
             "set in the workflow to ${{ toJSON(secrets) }}.")
    if not isinstance(data, dict):
        fail("ALL_SECRETS should be a JSON object of secret names to values.")
    return {k: v for k, v in data.items()
            if isinstance(v, str) and v and forwardable(k)}


_known_secrets: dict[str, str] | None = None


def known_secrets() -> dict[str, str]:
    """Secrets this run can see, from the workflow blob and the environment.

    Memoised, because the compose file and the .env file both need the
    same answer and must not be able to disagree about it.
    """
    global _known_secrets
    if _known_secrets is None:
        found = workflow_secrets()
        for var, value in os.environ.items():
            if value and forwardable(var):
                found.setdefault(var, value)
        _known_secrets = found
    return _known_secrets


def secrets_for_site(site: dict) -> list[str]:
    """The variable names this folder gets, patterns already expanded."""
    return resolve_secret_names(site.get("secret_env", []), known_secrets())


def resolve_secret_names(wanted: list[str], known: dict[str, str]) -> list[str]:
    """Expand any trailing-* patterns against the secrets that exist."""
    out: list[str] = []
    for item in wanted:
        if item.endswith("*"):
            prefix = item[:-1]
            hits = sorted(k for k in known
                          if k.startswith(prefix) and forwardable(k))
            out.extend(hits)
        elif forwardable(item):
            out.append(item)
    return sorted(dict.fromkeys(out))


def secret_env_file(sites: list[dict]) -> str:
    """The values behind the names in secretEnv, as a compose .env file.

    Read from this process's environment — in CI, the repository secrets.
    A missing one stops the deploy here, before anything on the server is
    touched, rather than leaving a container that cannot authenticate.

    Values are base64 encoded, and the variable gets a _B64 suffix.

    That is not for secrecy — anyone who can read the file can decode it.
    It is because no quoting style in a .env file survives every
    character: unquoted lets compose interpolate $, single quotes cannot
    contain an apostrophe, double quotes process backslashes. Base64 is
    letters, digits, + / and =, so there is nothing left for any parser to
    misread, and a password can contain absolutely anything.
    """
    known = known_secrets()
    wanted: dict[str, str] = {}
    missing: list[str] = []
    empty_patterns: list[str] = []
    for site in sites:
        asked = site.get("secret_env", [])
        names = secrets_for_site(site)
        for pattern in [a for a in asked if a.endswith("*")]:
            if not any(n.startswith(pattern[:-1]) for n in names):
                empty_patterns.append(f"{pattern} (for {site['folder']})")
        site["resolved_secrets"] = names
        for var in names:
            if var in wanted:
                continue
            value = known.get(var, "")
            if not value:
                missing.append(f"{var} (for {site['folder']})")
                continue
            if value != value.strip():
                # Not fatal — it may genuinely end in a space — but it is
                # almost always a paste that picked up a newline, and the
                # symptom otherwise is an unexplained authentication
                # failure hours later.
                log(f"WARNING: {var} starts or ends with whitespace. It is "
                    f"being used exactly as given; if authentication fails, "
                    f"re-paste it without the stray character.")
            wanted[var] = value

    if missing or empty_patterns:
        lines = []
        if missing:
            lines.append("Named in a site.json 'secretEnv' but not set:")
            lines += [f"  {m}" for m in missing]
        if empty_patterns:
            lines.append("These patterns matched no secret at all:")
            lines += [f"  {p}" for p in empty_patterns]
        visible = sorted(workflow_secrets())
        lines.append("")
        if visible:
            lines.append("Secrets this workflow can see (names only):")
            lines += [f"  {n}" for n in visible]
            lines.append("")
            lines.append("If the one you want is in that list, the name in "
                         "site.json does not match it. If it is not in the "
                         "list, add it in GitHub: Settings -> Secrets and "
                         "variables -> Actions -> New repository secret.")
        else:
            lines.append("This run can see NO repository secrets at all, "
                         "which means the workflow is not forwarding them. "
                         "The job's env: block needs this one line:")
            lines.append("")
            lines.append("    ALL_SECRETS: ${{ toJSON(secrets) }}")
        fail("\n".join(lines))

    lines = ["# Written by deploy.py. Values come from the repository",
             "# secrets. Never committed, never logged, never printed.",
             "# Base64 so that no character in a password can be misread by",
             "# a .env parser. The application decodes it.",
             *(f"{k}_B64={base64.b64encode(v.encode()).decode()}"
               for k, v in sorted(wanted.items()))]
    return "\n".join(lines) + "\n"


def wait_for_ssm(instance_id: str, timeout: int = 600) -> None:
    step("Waiting for the instance to register with SSM")
    deadline = time.time() + timeout
    while time.time() < deadline:
        info = ssm.describe_instance_information(
            Filters=[{"Key": "InstanceIds", "Values": [instance_id]}]
        )["InstanceInformationList"]
        if info and info[0]["PingStatus"] == "Online":
            log("online")
            return
        time.sleep(10)
    fail(
        f"{instance_id} never came online in SSM. A brand new instance takes a few "
        "minutes to install Docker — re-run the workflow. If it keeps failing, check "
        "that the instance profile is attached and the subnet reaches the internet."
    )


class RemoteError(RuntimeError):
    """A command failed on the instance. Raised so the caller can roll back."""


def wait_for_docker(instance_id: str, timeout: int = 900) -> None:
    """The SSM agent reports Online well before cloud-init has finished, so a
    first deploy can land while apt is still installing Docker. Wait for the
    bootstrap marker rather than trusting SSM's own readiness."""
    step("Waiting for the server bootstrap to finish")
    deadline = time.time() + timeout
    attempt = 0
    while time.time() < deadline:
        attempt += 1
        try:
            out = run_remote(
                instance_id,
                [
                    "command -v docker >/dev/null 2>&1 || { echo NOT_READY; exit 0; }",
                    "docker compose version >/dev/null 2>&1 || { echo NOT_READY; exit 0; }",
                    "systemctl is-active --quiet docker || { echo NOT_READY; exit 0; }",
                    "echo READY",
                ],
                "check bootstrap",
                timeout=120,
                quiet=True,
                raise_on_error=True,
            )
        except RemoteError:
            out = "NOT_READY"
        if "READY" in out and "NOT_READY" not in out:
            log("Docker is installed and running")
            return
        if attempt == 1:
            log("still installing Docker — this takes a few minutes on a new server")
        time.sleep(20)
    fail(
        "The server never finished installing Docker. Check the instance's "
        "/var/log/cloud-init-output.log via Session Manager."
    )


def run_remote(
    instance_id: str,
    commands: list[str],
    label: str,
    timeout: int = 1800,
    quiet: bool = False,
    raise_on_error: bool = False,
) -> str:
    cmd_id = ssm.send_command(
        InstanceIds=[instance_id],
        DocumentName="AWS-RunShellScript",
        Comment=label[:100],
        Parameters={"commands": commands, "executionTimeout": [str(timeout)]},
        TimeoutSeconds=600,
    )["Command"]["CommandId"]

    deadline = time.time() + timeout + 120
    while time.time() < deadline:
        time.sleep(4)
        try:
            inv = ssm.get_command_invocation(CommandId=cmd_id, InstanceId=instance_id)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "InvocationDoesNotExist":
                continue
            raise
        if inv["Status"] in {"Pending", "InProgress", "Delayed"}:
            continue
        out = inv.get("StandardOutputContent", "")
        if inv["Status"] == "Success":
            if out.strip() and not quiet:
                for line in out.strip().splitlines()[-25:]:
                    log(line)
            return out
        detail = (
            f"{label} failed on the instance ({inv['Status']}).\n\n"
            f"--- stdout ---\n{out[-2000:]}\n"
            f"--- stderr ---\n{inv.get('StandardErrorContent', '')[-3000:]}"
        )
        if raise_on_error:
            raise RemoteError(detail)
        fail(detail)
    msg = f"{label} timed out after {timeout}s."
    if raise_on_error:
        raise RemoteError(msg)
    fail(msg)


def account_id() -> str:
    """This account, from the credentials already in use. Never hardcoded:
    the two projects live in different accounts and a literal id in here
    would be a loaded gun."""
    return str(sts.get_caller_identity()["Account"])


def payload_bucket_name() -> str:
    """Bucket names are globally unique across all of AWS, so the account
    id goes in the name. That also makes it obvious which account owns
    it when you are looking at two."""
    if PAYLOAD_BUCKET:
        return PAYLOAD_BUCKET
    return f"{PROJECT}-deploys-{account_id()}"[:63].rstrip("-")


def ensure_payload_bucket(name: str) -> str:
    """Create it if it is not there, the same as every other ensure_* here.

    Private, and with a lifecycle rule that throws the tarballs away after
    a week — they are build artefacts, not something to keep paying for.
    """
    step("Payload bucket")
    try:
        s3.head_bucket(Bucket=name)
        log(f"reusing {name}")
        return name
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code not in ("404", "NoSuchBucket", "NotFound"):
            if code in ("403", "AccessDenied"):
                fail(
                    f"{name} exists but this account cannot read it. Bucket names "
                    "are global, so somebody else may hold that name — set "
                    '"payload_bucket" in config.json to something else.'
                )
            raise

    try:
        # us-east-1 is the one region that must NOT be given a
        # LocationConstraint. Passing it there is an InvalidLocationConstraint.
        if REGION == "us-east-1":
            s3.create_bucket(Bucket=name)
        else:
            s3.create_bucket(
                Bucket=name,
                CreateBucketConfiguration={"LocationConstraint": REGION},
            )
        s3.put_public_access_block(
            Bucket=name,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True, "IgnorePublicAcls": True,
                "BlockPublicPolicy": True, "RestrictPublicBuckets": True,
            },
        )
        s3.put_bucket_lifecycle_configuration(
            Bucket=name,
            LifecycleConfiguration={"Rules": [{
                "ID": "expire-deploy-tarballs",
                "Status": "Enabled",
                "Filter": {"Prefix": "deploys/"},
                "Expiration": {"Days": 7},
            }]},
        )
        log(f"created {name} — private, deploys/ expires after 7 days")
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", "?"))
        if code in ("AccessDenied", "AccessDeniedException"):
            fail(
                f"Not allowed to create {name} ({code}).\n\n"
                "The role this pipeline runs as needs these, on "
                f"arn:aws:s3:::{PROJECT}-deploys-* :\n"
                "    s3:CreateBucket, s3:PutBucketPublicAccessBlock,\n"
                "    s3:PutLifecycleConfiguration, s3:PutObject, s3:GetObject\n\n"
                "Add them to scripts/ci-iam-policy.json. The INSTANCE role\n"
                "needs nothing — the signed link carries its own permission."
            )
        raise
    return name


def payload_key(payload: bytes) -> str:
    """Hashed, so re-running the same code reuses one object instead of
    littering the bucket, and a changed payload cannot be mistaken for an
    old one."""
    return f"deploys/{PROJECT}/{hashlib.sha256(payload).hexdigest()[:16]}.tgz"


def inline_fetch(encoded: str) -> list[str]:
    return [f"echo '{encoded}' | base64 -d > /tmp/mfd/payload.tgz"]


def signed_fetch(payload: bytes) -> list[str]:
    """Upload, then hand the instance a link that expires.

    The link is in the SSM command history for fifteen minutes and reads
    one deploy tarball. Nothing is granted to the instance role, and the
    box needs no AWS CLI — only curl, which is already installed.
    """
    bucket = ensure_payload_bucket(payload_bucket_name())
    key = payload_key(payload)
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=payload,
                      ContentType="application/gzip")
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "?")
        fail(f"Could not write s3://{bucket}/{key} ({code}). The pipeline role "
             "needs s3:PutObject there.")
    url = s3.generate_presigned_url(
        "get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=900)
    log(f"uploaded to s3://{bucket}/{key}, link good for 15 minutes")
    return [
        # -f so an S3 error page is a failure here rather than a corrupt
        # tarball that fails three steps later for no obvious reason.
        'curl -fsS --retry 3 --retry-delay 2 --max-time 180 '
        f'-o /tmp/mfd/payload.tgz "{url}"',
    ]


def deploy_payload(instance_id: str, payload: bytes,
                   sites: list[dict[str, Any]]) -> None:
    """Ship the folders and bring the containers up.

    `sites` is needed because the images are built one at a time, and
    only this side knows which services have a build context — asking
    the box would mean parsing compose output in POSIX sh.
    """
    step("Shipping the folders and config")
    encoded = base64.b64encode(payload).decode()
    log(f"payload {len(payload):,} bytes raw, {len(encoded):,} encoded")

    # Inline while it fits — it is one fewer moving part and costs nothing.
    # Past the limit the pipeline provisions its own bucket rather than
    # stopping to ask, which is how everything else here works too.
    if len(encoded) <= MAX_PAYLOAD_BYTES and not PAYLOAD_BUCKET:
        fetch = inline_fetch(encoded)
    else:
        log(f"past the {MAX_PAYLOAD_BYTES:,} inline limit — shipping it via S3")
        fetch = signed_fetch(payload)

    run_remote(
        instance_id,
        [
            # SSM runs these with /bin/sh, which is dash on Ubuntu. dash has
            # no "pipefail", so keep every command POSIX.
            "set -eu",
            "umask 022",
            "rm -rf /tmp/mfd && mkdir -p /tmp/mfd",
            *fetch,
            # A truncated download untars into something half-right, so
            # check it really is a gzip file before trusting it.
            "gzip -t /tmp/mfd/payload.tgz",
            "tar xzf /tmp/mfd/payload.tgz -C /tmp/mfd",
            "rm -f /tmp/mfd/payload.tgz",
            # Keep the release that is currently live, so a failure can go back.
            f"rm -rf {PREV_DIR}",
            f"if [ -d {APP_DIR} ] && [ -n \"$(ls -A {APP_DIR} 2>/dev/null)\" ]; then cp -a {APP_DIR} {PREV_DIR}; fi",
            f"rm -rf {APP_DIR} && mkdir -p {APP_DIR}",
            f"cp -a /tmp/mfd/. {APP_DIR}/",
            "rm -rf /tmp/mfd",
            f"cd {APP_DIR}",
            "docker compose config -q",
            # compose config checks the compose file, not the Caddyfile. A bad
            # Caddyfile would crash-loop the proxy, so check it in a throwaway
            # container first, using an image that is already on the host.
            "docker run --rm -v \"$PWD/Caddyfile\":/etc/caddy/Caddyfile:ro "
            "caddy:2-alpine caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile",
            # ---------------------------------------------------------
            # Room to build in.
            #
            # Every deploy writes a new image. The old one is not
            # deleted, it is untagged — a dangling image nothing
            # references and nothing removes until the weekly cron.
            # Push six times in three days and the disk fills, and the
            # symptom is not "no space": it is a build that dies
            # halfway through "exporting layers" and a release that
            # rolls itself back.
            #
            # So: say how full the disk is, and if it is tight, clear
            # the junk BEFORE building rather than after failing.
            # Dangling images only, plus a capped build cache. Never
            # `image prune -a`, which would also delete the base images
            # and the previous release's tagged image.
            # ---------------------------------------------------------
            # ---------------------------------------------------------
            # Room to build in.
            #
            # Every deploy writes a new image. The old one is not
            # deleted, it is untagged - a dangling image nothing
            # references and nothing removes until the weekly cron.
            # Push six times in three days and the disk fills, and the
            # symptom is not "no space left": it is a build that dies
            # halfway through "exporting layers" and a release that
            # rolls itself back with no obvious reason.
            #
            # So: say how full the disk is, and if it is tight, clear
            # the junk BEFORE building rather than after failing.
            #
            # Dangling images only, plus a capped build cache. Never
            # `image prune -a`, which would also throw away the base
            # images and the previous release's tagged one.
            #
            # df -P and awk rather than df --output=, which is GNU only.
            # ---------------------------------------------------------
            # ---------------------------------------------------------
            # ROOM TO BUILD IN
            #
            # A t3.micro has 1 GB of RAM. `docker compose up --build`
            # builds every service AT ONCE, and two image builds on a
            # gigabyte is how a build dies partway through "exporting
            # layers" with no error worth reading — the kernel kills a
            # BuildKit worker and compose just says it failed.
            #
            # So: check the room, make sure swap is really on, then
            # build ONE AT A TIME. Twenty seconds slower, and it stops
            # being a coin toss.
            #
            # POSIX sh throughout — SSM runs /bin/sh, which is dash.
            # /proc/meminfo rather than `free`, which is not everywhere.
            # ---------------------------------------------------------
            "echo '--- what this box has to build with ---'",
            "awk '/MemTotal|MemAvailable|SwapTotal|SwapFree/ "
            "{printf \"  %-14s %6.0f MB\\n\", $1, $2/1024}' /proc/meminfo",
            "df -h / | tail -1",

            # Swap is what keeps a 1 GB box from losing a build. The
            # bootstrap makes it, but a rebuilt or resized box may not
            # have it, and a missing swapfile is silent until a build
            # dies. Check every time; it costs nothing when it is there.
            "SWAP=$(awk '/SwapTotal/ {print $2}' /proc/meminfo)",
            'if [ "${SWAP:-0}" -lt 524288 ]; then '
            'echo "swap is off or small - turning it on before building"; '
            "if [ ! -f /swapfile ]; then "
            "{ fallocate -l 2G /swapfile && chmod 600 /swapfile "
            "&& mkswap /swapfile >/dev/null 2>&1; } || true; fi; "
            "swapon /swapfile >/dev/null 2>&1 || true; "
            # Every line here ends "|| true". Swap is an optimisation,
            # and an optimisation that can kill a deploy is worse than
            # no optimisation: under `set -e` a read-only /etc/fstab
            # would stop the release for a reason that has nothing to
            # do with the release.
            "{ grep -q '^/swapfile' /etc/fstab 2>/dev/null "
            "|| echo '/swapfile none swap sw 0 0' >> /etc/fstab; } "
            "|| true; "
            "awk '/SwapTotal/ {printf \"  swap is now %.0f MB\\n\", "
            "$2/1024}' /proc/meminfo || true; "
            "fi",

            # Clear the junk before building if the disk is tight.
            # Dangling images and a capped cache only — never
            # `image prune -a`, which would also throw away the base
            # images and the previous release's tagged one.
            "USED=$(df -P / | awk 'NR==2 {gsub(\"%\",\"\",$5); print $5}')",
            'if [ "${USED:-0}" -ge 70 ]; then '
            'echo "disk is ${USED}% full - clearing space before the build"; '
            "docker image prune -f >/dev/null 2>&1 || true; "
            "docker builder prune -f --keep-storage 2GB >/dev/null 2>&1 "
            "|| true; "
            "df -h / | tail -1; "
            "fi",
            # One service at a time. Each one says what happened if it
            # fails, instead of leaving you to reason backwards from a
            # timestamp — and retries ONCE if the box ran out of
            # memory, because by then the failed build's workers have
            # exited and the room they were using is back.
            *[line for site in sites for line in (
                f"echo '--- building {site['folder']} ---'",
                f"if ! docker compose build {site['folder']}; then"
                f"  echo '--- that build failed. what the box looked like: ---';"
                "  awk '/MemTotal|MemAvailable|SwapTotal|SwapFree/"
                ' {printf \"    %-14s %6.0f MB\\n\", $1, $2/1024}\''
                " /proc/meminfo;"
                "  df -h / | tail -1;"
                "  OOM=$(dmesg 2>/dev/null | tail -60 |"
                " grep -ci -E 'killed process|out of memory' || true);"
                '  if [ "${OOM:-0}" -gt 0 ]; then'
                "    echo '    the kernel killed something for memory"
                " - this is the 1 GB box, not your code';"
                f"    echo '--- trying {site['folder']} once more, now that"
                " the room is back ---';"
                f"    docker compose build {site['folder']};"
                "  else"
                "    echo '    nothing in dmesg about memory, so this is"
                " the build itself';"
                "    exit 1;"
                "  fi;"
                "fi",
            )],
            "echo '--- starting them ---'",
            # No --build here: everything is already built, one at a
            # time, above. Compose recreates a container whose image
            # changed without being told to rebuild it.
            "docker compose up -d --remove-orphans --wait --wait-timeout 600",

            # ---------------------------------------------------------
            # Tidy up after a build that worked. AFTER, not before as a
            # matter of course: there is no reason to throw away a warm
            # cache on every push while the disk is fine.
            #
            # Rollback rebuilds from the source kept in /srv/mfd.prev
            # rather than from a saved image, so nothing here can take
            # the way back away.
            # ---------------------------------------------------------
            "echo '--- tidying up old images ---'",
            "BEFORE=$(df -P / | awk 'NR==2 {print $4}')",
            "docker image prune -f 2>&1 | tail -1 || true",
            "docker builder prune -f --keep-storage 2GB 2>&1 | tail -1 "
            "|| true",
            "AFTER=$(df -P / | awk 'NR==2 {print $4}')",
            'echo "freed $(( (AFTER - BEFORE) / 1024 )) MB"',
            "df -h / | tail -1",
            # The Caddyfile is a bind mount. Compose compares service
            # definitions, not file contents, so a changed Caddyfile alone
            # leaves the container running with the OLD config and nothing
            # looks wrong. Tell Caddy explicitly. The reload is graceful —
            # no restart, no dropped connections — and harmless if the
            # container was just recreated anyway.
            "echo '--- reloading caddy ---'",
            "docker compose exec -T caddy caddy reload "
            "--config /etc/caddy/Caddyfile --adapter caddyfile "
            "|| docker compose restart caddy",
            "docker compose ps --format '{{.Name}}\\t{{.State}}\\t{{.Status}}'",
        ],
        "deploy containers",
        raise_on_error=True,
    )


def health_check(instance_id: str, sites: list[dict[str, Any]]) -> bool:
    """Checks from inside the server, so it works before DNS or TLS exist."""
    step("Health check")
    checks = [
        f"docker compose exec -T caddy wget -q -T 10 -O /dev/null "
        f"http://{s['folder']}:{s['port']}/ && echo '{s['folder']} OK' "
        f"|| echo '{s['folder']} FAILED'"
        for s in sites
    ]
    out = run_remote(
        instance_id,
        ["set -u", f"cd {APP_DIR}", *checks],   # POSIX sh: no pipefail
        "health check",
        timeout=300,
        quiet=True,
    )

    seen, ok = set(), True
    for line in out.strip().splitlines():
        parts = line.split()
        if len(parts) != 2 or parts[1] not in {"OK", "FAILED"}:
            continue
        folder, verdict = parts
        seen.add(folder)
        log(f"{folder:<24} {'ok' if verdict == 'OK' else 'NOT RESPONDING'}")
        ok = ok and verdict == "OK"
    missing = {s["folder"] for s in sites} - seen
    for folder in sorted(missing):
        log(f"{folder:<24} no answer from the check at all")
    return ok and not missing


def verify_running_config(instance_id: str) -> bool:
    """Check the CA the live Caddy process is using, not the file we sent.

    Shipping a file and the process reading it are two different events. This
    asserts the second one actually happened.
    """
    step("Verifying the config Caddy is actually running")
    out = run_remote(
        instance_id,
        [
            "set -u",
            f"cd {APP_DIR}",
            "docker compose exec -T caddy wget -qO- http://127.0.0.1:2019/config/ 2>/dev/null"
            " | grep -o 'acme-staging-v02' | head -1 || true",
            "echo END_OF_CHECK",
        ],
        "verify running config",
        timeout=180,
        quiet=True,
    )
    running_staging = "acme-staging-v02" in out

    if running_staging == ACME_STAGING:
        log("staging" if ACME_STAGING else "production" + " — matches config.json")
        return True

    log("")
    log("MISMATCH between config.json and the running Caddy:")
    log(f"  config.json says  : {'staging' if ACME_STAGING else 'production'}")
    log(f"  Caddy is using    : {'staging' if running_staging else 'production'}")
    log("")
    log("The file was shipped but the process is running something else.")
    log("Recreating the Caddy container to force it.")
    run_remote(
        instance_id,
        [
            "set -eu",
            f"cd {APP_DIR}",
            "docker compose up -d --force-recreate --wait --wait-timeout 180 caddy",
        ],
        "force-recreate caddy",
        timeout=300,
    )
    return False


def rollback(instance_id: str) -> None:
    step("Rolling back to the previous release")
    run_remote(
        instance_id,
        [
            # SSM runs these with /bin/sh, which is dash on Ubuntu. dash has
            # no "pipefail", so keep every command POSIX.
            "set -eu",
            f"if [ ! -d {PREV_DIR} ]; then echo 'no previous release on disk'; exit 1; fi",
            f"rm -rf {APP_DIR} && cp -a {PREV_DIR} {APP_DIR}",
            f"cd {APP_DIR}",
            "docker compose up -d --build --remove-orphans --wait --wait-timeout 300",
            "docker compose exec -T caddy caddy reload "
            "--config /etc/caddy/Caddyfile --adapter caddyfile "
            "|| docker compose restart caddy",
            "docker compose ps --format '{{.Name}}\\t{{.State}}\\t{{.Status}}'",
        ],
        "rollback",
    )


# ----------------------------------------------------------------------------
# 9. Small operator commands
# ----------------------------------------------------------------------------

def show_status() -> None:
    inst = require_instance()
    step(f"Instance {inst['InstanceId']} — {inst['State']['Name']}")
    log(f"public IP: {inst.get('PublicIpAddress', '(none)')}")
    if inst["State"]["Name"] != "running":
        return
    run_remote(
        inst["InstanceId"],
        [
            f"cd {APP_DIR} 2>/dev/null || {{ echo 'nothing deployed yet'; exit 0; }}",
            "docker compose ps --format '{{.Name}}\\t{{.State}}\\t{{.Status}}'",
            "echo '--- disk ---'",
            "df -h / | tail -1",
            "echo '--- memory ---'",
            "free -h | head -2",
        ],
        "status",
    )


def show_logs(folder: str) -> None:
    inst = require_instance()
    step(f"Last 100 lines from {folder}")
    run_remote(
        inst["InstanceId"],
        [f"cd {APP_DIR}", f"docker compose logs --tail=100 --no-color {folder}"],
        f"logs {folder}",
        timeout=120,
    )


def _github_env(key: str, value: str) -> None:
    """Pass a fact to later workflow steps, when running inside Actions."""
    path = os.environ.get("GITHUB_ENV")
    if path:
        try:
            with open(path, "a") as fh:
                fh.write(f"{key}={value}\n")
        except OSError:
            pass


def off_switch_banner(instance_id: str, already_off: bool) -> None:
    step("THE SERVER IS OFF")
    log(f"instance : {instance_id}  ({'was already stopped' if already_off else 'just stopped'})")
    log("")
    log("YOUR SITES ARE DOWN. Nothing is answering on your domains.")
    log("This is not a fault — something asked for it.")
    log("")
    log("Still being charged while it is off:")
    log("  - the public IPv4 address, about $0.005/hour. Since February 2024")
    log("    AWS charges for every public IPv4 address, attached or idle, so")
    log("    stopping the server does not change this one either way.")
    log("  - the disk.")
    log("Not charged: the compute, which is the bulk of the bill.")
    log("")
    log("To pay nothing at all, --destroy instead of --stop. It rebuilds from")
    log("this repo in about ten minutes, but the new server gets a new IP, so")
    log("your DNS records have to follow it.")
    log("")
    log("To bring it back:")
    log('  set "server_off": false in config.json and push')
    log("  or Actions -> Run workflow -> action: start")
    log("")
    log("The containers restart by themselves on boot, so a start is enough.")
    log("You do not need to deploy again.")


def stop_server(quiet_if_off: bool = False) -> None:
    inst = find_instance()
    if not inst:
        log("No instance to stop.")
        return
    instance_id = inst["InstanceId"]
    state = inst["State"]["Name"]

    if state in {"stopped", "stopping"}:
        _github_env("MFD_SERVER_OFF", "true")
        off_switch_banner(instance_id, already_off=True)
        return

    step(f"Stopping {instance_id}")
    ec2.stop_instances(InstanceIds=[instance_id])
    log("waiting for it to stop")
    ec2.get_waiter("instance_stopped").wait(InstanceIds=[instance_id])
    _github_env("MFD_SERVER_OFF", "true")
    off_switch_banner(instance_id, already_off=False)


def start_server() -> None:
    inst = find_instance()
    if not inst:
        fail(f"No instance tagged Name={SERVER_TAG}. Run a deploy to create one.")
    instance_id = inst["InstanceId"]
    state = inst["State"]["Name"]

    if state == "running":
        step(f"{instance_id} is already running")
        log(f"public IP: {inst.get('PublicIpAddress', '(none)')}")
        return

    step(f"Starting {instance_id}")
    ec2.start_instances(InstanceIds=[instance_id])
    ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id])
    public_ip = ensure_elastic_ip(instance_id, plan=False)

    step("Back on")
    log(f"public IP: {public_ip}")
    log("The containers restart on boot, so the sites should answer within a")
    log("minute. Nothing else to do — but remember to set \"server_off\": false")
    log("in config.json, or the next push will switch it off again.")


def destroy() -> None:
    step("Destroying")
    inst = find_instance()
    if inst:
        ec2.terminate_instances(InstanceIds=[inst["InstanceId"]])
        log(f"terminating {inst['InstanceId']}")
    for addr in ec2.describe_addresses(
        Filters=[{"Name": "tag:Project", "Values": [PROJECT]}]
    )["Addresses"]:
        ec2.release_address(AllocationId=addr["AllocationId"])
        log(f"released {addr['PublicIp']}")
    log("security group, role and profile were left alone — they cost nothing.")


# ----------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Provision and deploy multi-folder-domain.")
    parser.add_argument("--plan", action="store_true", help="show what would change, change nothing")
    parser.add_argument("--status", action="store_true", help="what is running right now")
    parser.add_argument("--logs", metavar="FOLDER", help="last 100 log lines from one container")
    parser.add_argument("--rollback", action="store_true", help="put the previous release back")
    parser.add_argument("--stop", action="store_true", help="switch the server off (keeps everything)")
    parser.add_argument("--start", action="store_true", help="switch the server back on")
    parser.add_argument("--destroy", action="store_true", help="terminate the instance, release the IP")
    args = parser.parse_args()

    if args.destroy:
        return destroy()
    if args.stop:
        return stop_server()
    if args.start:
        return start_server()
    if args.status:
        return show_status()
    if args.logs:
        return show_logs(args.logs)
    if args.rollback:
        return rollback(require_instance()["InstanceId"])

    # The off switch wins over everything. Checked before any work is done, so
    # a run with it set never builds, ships or touches a container.
    if SERVER_OFF:
        log('config.json has "server_off": true')
        return stop_server()

    sites, problems = load_sites()
    step(f"Deploying {len(sites)} site(s)")
    for site in sites:
        names = ", ".join([site["domain"], *site["aliases"]])
        kind = "own Dockerfile" if site["own_dockerfile"] else "static (nginx)"
        log(f"{site['folder']:<20} {names:<40} [{kind}]")

    notready = [(f, w) for f, w, sev in problems if sev == "notready"]
    broken = [(f, w) for f, w, sev in problems if sev == "broken"]

    if notready:
        step(f"Ignored {len(notready)} folder(s) with no domain set")
        for folder, why in notready:
            log(f"{folder:<20} {why}")

    if broken:
        step(f"SKIPPED {len(broken)} folder(s) with problems — the rest still deploy")
        for folder, why in broken:
            log(f"{folder:<20} {why}")
        log("")
        log("A skipped folder is not deployed. If it was live before, its")
        log("container is removed and that domain stops answering.")

    if ACME_STAGING:
        log("")
        log("acme_staging is ON — certificates will be untrusted test ones.")
        live = []
        for site in sites:
            for name in [site["domain"], *site["aliases"]]:
                try:
                    import socket
                    if socket.gethostbyname(name):
                        live.append(name)
                except OSError:
                    pass
        if live:
            log("")
            log("  *** WARNING: these names already resolve, so the site is LIVE:")
            for name in live[:6]:
                log(f"      {name}")
            log("")
            log("  Test certificates on a live site are not a soft warning. This")
            log("  config sends Strict-Transport-Security, so once a browser has")
            log("  seen the site it will REFUSE to let a visitor click through a")
            log("  certificate error at all. The site becomes unreachable.")
            log("")
            log('  If you did not mean this, set "acme_staging": false and push.')
        else:
            log("Turn it off once a real deploy has worked end to end.")

    sg_id = ensure_security_group(args.plan)
    profile = ensure_instance_profile(args.plan)
    inst = ensure_instance(sg_id, profile, args.plan)
    instance_id = inst["InstanceId"]
    public_ip = ensure_elastic_ip(instance_id, args.plan)
    if any(s.get("s3_bucket") for s in sites):
        ensure_container_credentials(instance_id, args.plan)

    caddyfile = build_caddyfile(sites)
    compose = build_compose(sites, caddyfile)

    unmanaged = (
        sync_dns(sites, public_ip, args.plan)
        if MANAGE_DNS
        else [n for s in sites for n in [s["domain"], *s["aliases"]]]
    )

    if args.plan:
        step("Caddyfile that would be written")
        # --plan output lands in CI logs, so the password hash is shown
        # as REDACTED there. The file written to the server has the
        # real value.
        print(build_caddyfile(sites, redact=True))
        step("docker-compose.yml that would be written")
        print(compose)
        step("Plan complete — nothing was changed.")
        if broken and FAIL_ON_SKIPPED:
            sys.exit(1)
        return

    wait_for_ssm(instance_id)
    wait_for_docker(instance_id)

    try:
        deploy_payload(instance_id,
                       build_payload(sites, caddyfile, compose),
                       sites)
        verify_running_config(instance_id)
        healthy = health_check(instance_id, sites)
        reason = "" if healthy else "the new release did not come up healthy"
    except RemoteError as exc:
        healthy = False
        reason = "the deploy itself failed"
        print(f"\n{exc}", file=sys.stderr, flush=True)

    if not healthy:
        step(f"Rolling back — {reason}")
        try:
            rollback(instance_id)
            put_back = "The previous release has been put back."
        except Exception:
            put_back = (
                "WARNING: the rollback also failed. Run `python deploy.py --status` "
                "to see what state the server is in."
            )
        fail(
            f"Deploy aborted because {reason}. {put_back}\n"
            "Run `python deploy.py --logs FOLDER` to see why."
        )

    step("Done")
    log(f"instance : {instance_id}")
    log(f"public IP: {public_ip}")

    if unmanaged:
        print("\n  These names still need an A record pointing at that IP:\n")
        for name in unmanaged:
            print(f"    {name:<40} A    {public_ip}")
        print(
            "\n  Caddy asks for a certificate the first time a domain resolves here,\n"
            "  so HTTPS starts working a minute or two after DNS propagates.\n"
        )
    else:
        print("\n  All domains are pointed at the server. Nothing left to do.\n")

    if broken and FAIL_ON_SKIPPED:
        step("Finished, but one or more folders have problems")
        for folder, why in broken:
            log(f"{folder:<20} {why}")
        log("")
        log("The healthy sites are live. This run is marked failed so the")
        log("broken folders don't go unnoticed. Set \"fail_on_skipped\": false")
        log("in config.json if you would rather have a warning.")
        sys.exit(1)


if __name__ == "__main__":
    main()