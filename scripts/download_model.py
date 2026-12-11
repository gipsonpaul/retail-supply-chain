"""Download the small meaning-search model (about 90 MB) into models/all-MiniLM-L6-v2 so the app can run offline.

    python scripts/download_model.py

Uses curl (built into Windows 10/11, macOS and Linux). The model is "all-MiniLM-L6-v2" from Hugging Face (Apache-2.0 licence).
"""
import os
import shutil
import subprocess
import sys

BASE = "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main"
FILES = ["config.json", "config_sentence_transformers.json", "modules.json", "sentence_bert_config.json", "tokenizer.json",
         "tokenizer_config.json", "special_tokens_map.json", "vocab.txt", "1_Pooling/config.json", "model.safetensors"]
DEST = os.path.join(os.path.dirname(__file__), "..", "models", "all-MiniLM-L6-v2")


def main() -> int:
    if not shutil.which("curl"):
        print("curl was not found. Install it, or download the files listed in this script by hand into", os.path.abspath(DEST))
        return 1
    for f in FILES:
        target = os.path.join(DEST, *f.split("/"))
        if os.path.exists(target) and os.path.getsize(target) > 0:
            print("have", f)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        print("downloading", f, "...")
        r = subprocess.run(["curl", "-fsSL", "--retry", "3", "-m", "600", "-o", target, f"{BASE}/{f}"])
        if r.returncode != 0:
            if os.path.exists(target):
                os.remove(target)
            print("FAILED:", f, "(check your internet / proxy and run again)")
            return 1
    print("Done. Model is in", os.path.abspath(DEST))
    return 0


if __name__ == "__main__":
    sys.exit(main())
