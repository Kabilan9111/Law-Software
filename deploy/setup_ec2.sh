#!/usr/bin/env bash
# ==============================================================================
# LexFlow AWS EC2 Automated Provisioning Script
# Target OS: Ubuntu 24.04 LTS (x86_64 or arm64)
# Target AWS Region: ap-south-2 (Hyderabad)
# ==============================================================================
set -euo pipefail

echo "==> Updating package repository..."
sudo apt-get update -y
sudo apt-get upgrade -y

echo "==> Installing system dependencies (Python, Tesseract OCR, Nginx)..."
sudo apt-get install -y \
    python3 \
    python3-pip \
    python3-venv \
    tesseract-ocr \
    tesseract-ocr-eng \
    nginx \
    git \
    curl \
    certbot \
    python3-certbot-nginx

echo "==> Setting up LexFlow application directory at /opt/lexflow..."
sudo mkdir -p /opt/lexflow
sudo chown -R ubuntu:ubuntu /opt/lexflow

# If cloning directly or copying code:
cd /opt/lexflow

echo "==> Initializing Python virtual environment..."
python3 -m venv venv
./venv/bin/pip install --upgrade pip setuptools wheel
./venv/bin/pip install -r requirements.txt

echo "==> Installing systemd service..."
sudo cp deploy/lexflow.service /etc/systemd/system/lexflow.service
sudo systemctl daemon-reload
sudo systemctl enable lexflow

echo "==> Configuring Nginx..."
sudo cp deploy/nginx-lexflow.conf /etc/nginx/sites-available/lexflow.conf
sudo ln -sf /etc/nginx/sites-available/lexflow.conf /etc/nginx/sites-enabled/lexflow.conf
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl restart nginx

echo "==> Starting LexFlow service..."
sudo systemctl restart lexflow

echo "==> Checking health..."
sleep 3
curl -s http://127.0.0.1:8000/api/health | python3 -m json.tool

echo "==> Setup completed successfully!"

