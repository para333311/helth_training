"""홀덤 퀴즈 버튼 — paracano tools/홀덤카드.py 가 채널에 올린 퀴즈 카드의 보기 버튼을 받는다(2026-11-28).

callback "hq:<문제id>:<보기>"  (예 hq:q07:레이즈)
· 누르면 그 카드에 답장으로 ✅/❌ · 정답 · 까닭 2줄, 버튼은 걷는다.
· 주인만 장부에 적는다(~/.volcano/홀덤카드/퀴즈장부.jsonl) — 노션 퀘스트판이 「홀덤 퀴즈」 미션으로 읽는다.
· 문제 은행은 paracano 저장소 볼케이노/_소재/홀덤/퀴즈.json (읽기만).
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

HOME = Path.home()
문제파일 = HOME / "paracano" / "볼케이노" / "_소재" / "홀덤" / "퀴즈.json"
장부 = HOME / ".volcano" / "홀덤카드" / "퀴즈장부.jsonl"


def _문제(qid: str) -> dict | None:
    try:
        for q in json.loads(문제파일.read_text(encoding="utf-8"))["문제"]:
            if q["id"] == qid:
                return q
    except Exception:
        log.exception("홀덤 퀴즈 문제 못 읽음")
    return None


def 답장글(q: dict, 고름: str) -> str:
    맞음 = 고름 == q["정답"]
    머리 = f"✅ 정답! {q['정답']}" if 맞음 else f"❌ 아쉬워요 — 고른 답 {고름} · 정답 {q['정답']}"
    return "\n".join([머리, "", *("· " + w for w in q["까닭"])])


def handle(cq: dict, tg, owner_id: int, tz) -> tuple[str, bool]:
    """(토스트, show_alert) 를 돌려준다. 답장·버튼 걷기·장부까지 여기서."""
    parts = (cq.get("data") or "").split(":")
    if len(parts) != 3:
        return "", False
    _, qid, 고름 = parts
    q = _문제(qid)
    if not q or 고름 not in q["보기"]:
        return "문제를 못 찾았어요.", False
    user_id = (cq.get("from") or {}).get("id")
    맞음 = 고름 == q["정답"]
    if owner_id and user_id != owner_id:
        return ("정답!" if 맞음 else f"정답은 {q['정답']}"), False
    msg = cq.get("message") or {}
    chat, mid = (msg.get("chat") or {}).get("id"), msg.get("message_id")
    if chat and mid:
        try:   # 버튼을 먼저 걷는다 — 두 번 눌러 두 번 적히는 것을 막음
            tg.call("editMessageReplyMarkup", chat_id=chat, message_id=mid, reply_markup={"inline_keyboard": []})
        except Exception as exc:
            if "not modified" in str(exc):
                return "이미 답한 문제예요.", False
            log.warning("퀴즈 버튼 걷기 실패: %s", exc)
        try:
            tg.call("sendMessage", chat_id=chat, text=답장글(q, 고름), reply_to_message_id=mid)
        except Exception as exc:
            log.warning("퀴즈 답장 실패: %s", exc)
    try:
        장부.parent.mkdir(parents=True, exist_ok=True)
        줄 = {"때": datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S"), "날": datetime.now(tz).strftime("%Y-%m-%d"),
             "id": qid, "고름": 고름, "정답": q["정답"], "맞음": 맞음, "난이도": q.get("난이도"), "메시지": mid}
        with open(장부, "a", encoding="utf-8") as f:
            f.write(json.dumps(줄, ensure_ascii=False) + "\n")
    except Exception:
        log.exception("퀴즈 장부 못 씀")
    return ("✅ 정답!" if 맞음 else "❌ 오답 — 답장을 보세요"), False
