"""러닝 노트 — 채널 글을 data/러닝노트.jsonl 에 적고 paracano tools/러닝노트.py 가 노션에 옮긴다(12/9)."""
import json
import re
import subprocess
import sys
from pathlib import Path

장부 = Path(__file__).resolve().parent.parent / "data" / "러닝노트.jsonl"
옮김 = Path.home() / "paracano" / "tools" / "러닝노트.py"


_러닝 = re.compile(r"러닝|런닝|러너|달리|달렸|달린|뛰|뛴|뛸|조깅|하프|마라톤|페이스|케이던스|심박|러닝화|플리|\d ?(km|키로|케이)", re.I)


def 확실(text: str) -> bool:
    """러닝 낱말이 있으면 바로 노션 · 없으면 파라님께 물음(12/9 「애매하면 텔로 물어봐」)."""
    return bool(_러닝.search(text))


def 러닝글(text: str) -> bool:
    """낱말로 고르지 않는다 — 「러너」 책 글을 놓침(12/9). 파라님이 쓴 글은 명령·몸무게만 빼고 다 담는다."""
    return bool(text) and not text.startswith(("/", "몸무게"))


def 받기(mid: int, 때, text: str, 확정: bool = True) -> None:
    장부.parent.mkdir(exist_ok=True)
    with 장부.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"id": mid, "날": 때.strftime("%Y-%m-%d %H:%M"), "글": text, "확정": 확정}, ensure_ascii=False) + "\n")
    if 확정 and 옮김.exists():
        subprocess.Popen([sys.executable, str(옮김)], start_new_session=True)


def 답(mid: int, 예: bool) -> None:
    """물음 단추 답 — 같은 id 줄을 다시 적는다(옮기는 쪽은 id 마다 마지막 줄만 봄)."""
    글 = None
    for l in 장부.open(encoding="utf-8"):
        x = json.loads(l)
        if x["id"] == mid:
            글 = x
    if not 글:
        return
    글["확정"] = 예
    with 장부.open("a", encoding="utf-8") as f:
        f.write(json.dumps(글, ensure_ascii=False) + "\n")
    if 예 and 옮김.exists():
        subprocess.Popen([sys.executable, str(옮김)], start_new_session=True)
