# DYMO LabelWriter Wireless emulator -> USB LabelWriter 450
# Run with host networking (mDNS multicast) and the usblp device, see compose.yaml.
FROM python:3.15-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
# libusb: for --device usb (no usblp driver, e.g. OrbStack USB passthrough)
RUN apt-get update \
 && apt-get install -y --no-install-recommends libusb-1.0-0 \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir -r requirements.txt \
 && useradd --system --no-create-home --groups lp dymoghost

COPY dymoghost/ dymoghost/

# /dev/usb/lpN is root:lp 0660 -> run unprivileged as a member of lp (gid 7)
USER dymoghost
EXPOSE 9100/tcp 5353/udp
ENTRYPOINT ["python", "-m", "dymoghost"]
