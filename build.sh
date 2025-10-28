#!/usr/bin/env bash
# Build script for Render

set -o errexit  # exit on error

# Install Python dependencies
pip install --upgrade pip
pip install -r requirements.txt

# Create necessary directories
mkdir -p uploads
mkdir -p data

echo "Build completed successfully!"