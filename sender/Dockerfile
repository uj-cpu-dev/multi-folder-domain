# Sender — stage 2a. Nothing sends yet.
#
# One dependency: boto3, and only for S3. The HTTP server is the standard
# library, and when the real sending arrives smtplib is too — so this image
# stays small and there is no lockfile to ship.
#
# Alpine's busybox provides wget, which is what the compose healthcheck
# uses to hit "/". That matters: "/" returns 503 when the bucket cannot be
# read, wget exits non-zero, the container never goes healthy, and
# deploy.py rolls the release back by itself.
FROM python:3.12-alpine

WORKDIR /app

# No cache dir keeps the layer small; boto3 is pure Python so there is
# nothing to compile and no build dependencies to install.
RUN pip install --no-cache-dir "boto3>=1.34,<2"

COPY app.py .

# Must match "port" in site.json — deploy.py points Caddy at this.
EXPOSE 3000

# -u so logs appear in `docker compose logs sender` straight away rather
# than sitting in a buffer.
CMD ["python", "-u", "app.py"]
