"""러닝 노트 — 채널 글을 data/러닝노트.jsonl 에 적고 paracano tools/러닝노트.py 가 노션에 옮긴다(12/9)."""
import json
import re
import subprocess
import sys
from pathlib import Path

장부 = Path(__file__).resolve().parent.parent / "data" / "러닝노트.jsonl"
옮김 = Path.home() / "paracano" / "tools" / "러닝노트.py"
_러닝 = re.compile(r"러닝|런닝|달리|달렸|달린|뛰|뛴|뛸|조깅|하프|마라톤|페이스|케이던스|심박|\d ?(km|키로|케이)", re.I)


def 러닝글(text: str) -> bool:
    return bool(text) and not text.startswith("/") and bool(_러닝.search(text))


def 받기(mid: int, 때, text: str) -> None:
    장부.parent.mkdir(exist_ok=True)
    with 장부.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"id": mid, "날": 때.strftime("%Y-%m-%d %H:%M"), "글": text}, ensure_ascii=False) + "\n")
    if 옮김.exists():
        subprocess.Popen([sys.executable, str(옮김)], start_new_session=True)
