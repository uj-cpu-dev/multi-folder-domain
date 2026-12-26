# Sender — stage 4. It can send, one message at a time, to an
# address named in sender.json's testRecipients and nowhere else.
#
# Two dependencies: boto3 for S3, dnspython for the MX lookups. The HTTP
# server, the CSV reading and the multipart parsing are all standard
# library, and so is smtplib when the sending arrives — so this image stays
# small and there is no lockfile to ship.
#
# Alpine's busybox provides wget, which is what the compose healthcheck
# uses to hit "/". That matters: "/" returns 503 when the bucket cannot be
# read, wget exits non-zero, the container never goes healthy, and
# deploy.py rolls the release back by itself.
FROM python:3.12-alpine

WORKDIR /app

# Both are pure Python, so nothing compiles and no build tools are needed.
# tzdata because alpine ships no /usr/share/zoneinfo, and without it
# ZoneInfo("Europe/London") raises at startup. It is pure Python too,
# so the no-build-tools promise above still holds.
RUN pip install --no-cache-dir "boto3>=1.34,<2" "dnspython>=2.6,<3" "tzdata"

COPY app.py ui.py composeui.py auth.py sendbudget.py preflight.py \
     senderconfig.py proxy.py \
     mailer.py messages.py maildoc.py mailscore.py listimport.py \
     runner.py ./
# listcheck.py is not copied: nothing imports it since the CSV scan
# moved to listimport.py. The file stays in the repo for now.

# The sending rules. Every number that decides who gets email and
# when, so a change to them is a commit rather than an edit on the box.
COPY sender.json ./

# One file per message, read at startup.
COPY messages/ ./messages/

# Must match "port" in site.json — deploy.py points Caddy at this.
EXPOSE 3000

# -u so logs show up in `docker compose logs sender` straight away.
CMD ["python", "-u", "app.py"]
