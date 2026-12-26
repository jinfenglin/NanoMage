#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

# Pin the weights and custom Transformers code to the same Microsoft release.
model=https://huggingface.co/microsoft/Mage-VL/resolve/d88b153285f1633a61b2f693c59c8576693af185
examples=https://raw.githubusercontent.com/microsoft/Mage/ebe8581c2b28581ee204e94685b23dc5f65b3437/mage_vl/assets/examples
mkdir -p .cache/Mage-VL
cd .cache
while read -r digest file; do
    if [[ -f "$file" ]]; then
        echo "$digest  $file" | shasum -a 256 -c - && continue
        echo "Checksum failed. Move .cache/$file aside and rerun setup." >&2
        exit 1
    fi
    case "$file" in
        ggml-base-q5_1.bin) url="https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/$file" ;;
        Mage-VL/*) url="$model/${file#Mage-VL/}" ;;
        soccer-broadcast.mp4) url="$examples/$file" ;;
    esac
    echo "Downloading $file"
    curl --fail --location --retry 3 --continue-at - --output "$file.part" "$url"
    echo "$digest  $file.part" | shasum -a 256 -c -
    mv "$file.part" "$file"
done < ../assets.sha256
