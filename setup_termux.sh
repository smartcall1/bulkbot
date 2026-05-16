#!/data/data/com.termux/files/usr/bin/bash
# Bulk Volume Bot - Termux 설치
set -e

echo "=== Bulk Volume Bot Termux Setup ==="

pkg update -y
pkg install -y python rust binutils

pip install --upgrade pip
pip install bulk-keychain requests base58 PyNaCl

echo ""
echo "=== 설치 완료 ==="
echo ""
echo "사용법:"
echo "  export BULK_SECRET_KEY='your_solana_secret_key_base58'"
echo "  python bulk.py setup    # 레버리지 설정"
echo "  python bulk.py run      # 볼륨봇 시작"
