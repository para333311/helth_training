"""채널에 발행하는 개별 잡들."""

from __future__ import annotations

import logging
import random
from datetime import date, datetime

from .cards import render_photo_quote, render_quote
from .content import WEEKDAY_THEME, Content, progress_bar
from .photos import PhotoSource
from .store import Store
from .tg import Telegram, TelegramError

log = logging.getLogger("jobs")

# 채널 인원이 이 수보다 적으면 "87명이 인증했습니다" 류의 숫자 문구를 생략한다.
# 구독자 2명짜리 채널에서 숫자를 노출하면 오히려 의욕이 깎인다.
MIN_MEMBERS_FOR_STATS = 15

MILESTONES = {7: "일주일 채우셨습니다.\n습관이 만들어지기 시작하는 지점이 딱 여기입니다.",
              21: "3주입니다.\n이제 안 하는 게 어색해지기 시작합니다.",
              50: "50일.\n여기까지 오셨으면 이건 이미 습관입니다.",
              84: "시즌 완주입니다.\n84일 전의 나와 지금의 나는 다른 사람입니다."}


class Publisher:
    def __init__(self, cfg, tg: Telegram, store: Store, content: Content,
                 photos: PhotoSource | None, feeds=None):
        self.cfg = cfg
        self.tg = tg
        self.store = store
        self.content = content
        self.photos = photos
        self.feeds = feeds
        self._member_count: int | None = None

    # --- 도우미 -------------------------------------------------------------

    def _rng(self, salt: str, now: datetime) -> random.Random:
        """같은 슬롯에서 재시도해도 같은 결과가 나오도록 시드를 고정."""
        return random.Random(f"{salt}:{now:%Y-%m-%d-%H}")

    def _interval_slot(self, now: datetime) -> int:
        """자극 드롭 간격(PHOTO_INTERVAL_MINUTES) 기준 오늘 몇 번째 슬롯인지.

        interval=60 이면 시간과 같은 값이라 기존 동작과 동일하지만, 30분처럼
        한 시간에 두 번 도는 간격에서는 슬롯이 매번 달라져 같은 시간 안에
        같은 명언/사진/영상이 중복 발행되는 걸 막는다.
        """
        return (now.hour * 60 + now.minute) // self.cfg.photo_interval_minutes

    def _interval_rng(self, salt: str, now: datetime) -> random.Random:
        """같은 슬롯에서 재시도해도 같은 결과, 다음 슬롯에서는 다른 결과가 나오도록."""
        return random.Random(f"{salt}:{now:%Y-%m-%d}-{self._interval_slot(now)}")

    def _today(self, now: datetime) -> date:
        return now.date()

    def _d_index(self, now: datetime) -> int:
        return self.cfg.day_index(self._today(now))

    def _week_rotation(self, now: datetime) -> int:
        return max(0, (self._d_index(now) - 1) // 7)

    def member_count(self) -> int:
        if self._member_count is None:
            try:
                self._member_count = self.tg.call(
                    "getChatMemberCount", chat_id=self.cfg.channel_id)
            except TelegramError:
                self._member_count = 0
        return self._member_count

    def _send(self, text: str, **kw) -> dict | None:
        # 파라님 11/27 「매번 오는 메시지에 오운완 버튼 달까?」 — 오늘 아직 안 했으면 글마다 [💪 오운완 했다] 한 단추
        if "reply_markup" not in kw and self.cfg.solo_mode and self.cfg.owner_id:
            try:
                today = datetime.now(self.cfg.tz).date()
                if self.store.stats(self.cfg.owner_id, today)["last_done"] != today:
                    kw["reply_markup"] = {"inline_keyboard": [[{"text": "💪 오운완 했다", "callback_data": f"checkin:done:{today.isoformat()}"}]]}
            except Exception:  # noqa: BLE001 — 단추는 덤, 글은 꼭 간다
                pass
        try:
            msg = self.tg.send_message(self.cfg.channel_id, text, **kw)
        except TelegramError as exc:
            log.error("발행 실패: %s", exc)
            return None
        self._log_sent("텍스트", msg, text.split("\n")[0])
        return msg

    def _log_sent(self, kind: str, msg: dict | None, summary: str = "") -> None:
        """무엇을 어디로 보냈는지 남긴다.

        성공했을 때 아무 로그도 없으면 "발행은 됐다는데 채널에 없다"는 상황에서
        어디로 갔는지 추적할 방법이 사라진다.
        """
        if not msg:
            return
        chat = msg.get("chat", {})
        where = chat.get("title") or chat.get("username") or chat.get("first_name", "?")
        log.info(
            "발행함 [%s] → %s (%s, id=%s) msg=%s %s",
            kind, where, chat.get("type", "?"), chat.get("id", "?"),
            msg.get("message_id", "?"), summary[:40],
        )

    # --- 잡 -----------------------------------------------------------------

    def motivation_drop(self, now: datetime) -> None:
        """1시간 주기 자극. 세 종류를 돌려가며 낸다.

          0) 유튜브 링크  — "남들도 지금 하고 있다"는 신호가 가장 세고, 누르면 따라할 수 있다
          1) 사진        — 내가 보낸 오운완 사진 또는 스톡
          2) 명언 카드    — 직접 그린 이미지

        앞의 것이 안 되면 뒤로 넘어가고, 전부 안 되면 텍스트로 대체한다.
        어떤 경우에도 그 시간대가 비지 않는다.
        """
        # 2026-09-25 파라님 「주기는 한 시간 한 장」 — MOTIVATION_MODE=photo 면 매 시각 사진 카드가 먼저다.
        # 사진이 없을 때만 명언 카드 → 텍스트. 유튜브 링크는 07:00·19:30 따로 나간다.
        if getattr(self.cfg, "motivation_mode", "") == "photo":
            if self._photo_drop(now) or self._quote_drop(now):
                return
            self._text_drop(now)
            return
        order = self._interval_slot(now) % 3

        if order == 0 and self.feeds and self._video_drop(now):
            return
        if order == 2 and self._quote_drop(now):
            return
        if self._photo_drop(now):
            return
        # 사진 소스가 비어 있으면 명언 카드로, 그것도 안 되면 텍스트로
        if self._quote_drop(now):
            return
        self._text_drop(now)

    def weight_card(self, now: datetime) -> None:
        """매주 몸무게 묻는 카드 — 버튼으로 기록(파라님 2026-09-25). 다른 숫자는 봇에게 /weight 73.4"""
        from .goals import weight_buttons, 다음단계, load
        last = self.store.last_weight(self.cfg.owner_id) if self.cfg.owner_id else None
        last = last if last is not None else load().get("몸무게", {}).get("시작", 75.0)
        nxt = 다음단계(last, load())
        text = (f"⚖️ 이번 주 몸무게는?\n\n지난 기록 {last:.1f}kg"
                + (f"\n{nxt['차']}차 목표 {nxt['kg']:.0f}kg까지 {last - nxt['kg']:.1f}kg" if nxt else "")
                + "\n\n아래에서 눌러 주세요 · 다른 숫자는 봇에게 /weight 73.4")
        self._send(text, reply_markup={"inline_keyboard": weight_buttons(last)})

    def goals_card(self, now: datetime) -> None:
        from .goals import goals_text
        last = self.store.last_weight(self.cfg.owner_id) if self.cfg.owner_id else None
        self._send(goals_text(last, self.running.longest()))

    # --- 마라톤 (bot/running.py · 카드는 전부 06:00) ---------------------------------

    @property
    def running(self):
        if not hasattr(self, "_running"):
            from .running import Running
            self._running = Running(self.store, self.cfg.owner_id)
        return self._running

    def run_morning(self, now: datetime) -> None:
        card = self.running.morning_card(now.date())
        if card:
            self._send(card[0], **({"reply_markup": {"inline_keyboard": card[1]}} if card[1] else {}))

    def run_weekend(self, now: datetime) -> None:
        card = self.running.weekend_card(now.date())
        if card:
            self._send(card[0], **({"reply_markup": {"inline_keyboard": card[1]}} if card[1] else {}))

    def run_weekly(self, now: datetime) -> None:
        from datetime import timedelta
        from .running import monday
        last_mon = monday(now.date()) - timedelta(days=7)
        self.running.record_week_streak(last_mon)
        note = self.running.advance_week(last_mon)
        self._send(self.running.weekly_text(now.date(), note))

    def shealth_sync(self, now: datetime, quiet: bool = False) -> None:
        """15분마다 — 삼성헬스(Health Sync → 드라이브)의 새 운동을 기록하고 오운완에 한 통. 달리기는 마라톤 셈·신기록까지.
        quiet=True 는 처음 채울 때(지난 것은 조용히 적기만)."""
        import random
        from . import shealth
        from .running import PRAISE, PRAISE_BIG
        if not shealth.connected():
            return
        R = self.running
        try:
            ws = shealth.fetch(lambda name: bool(R.state("sh:" + name)))
        except Exception as exc:
            log.warning("삼성헬스 가져오기 실패: %s", exc)
            return
        for w in ws:
            # 이틀 넘은 운동은 적기만 — 과거 데이터(2024~) 내보내기가 쏟아지면 방이 「새 기록」 으로 도배된다(9/29)
            q = quiet or (now.date() - w["day"]).days > 2
            R.set_state("sh:" + w["id"], w["kind"])
            if shealth.noise(w):
                continue
            minutes = w["seconds"] / 60
            head = f"💪 [파라] {w['name']}" + (f" {w['km']:.2f}km" if w["km"] >= 0.05 else "")
            L = [f"{w['day'].month}/{w['day'].day} {w['hm']}", shealth.dur(minutes)]
            if w["run"] or w["kind"] in ("WALKING", "HIKING"):
                L.append(("페이스 " + shealth.pace(w["km"], minutes)) if w["km"] >= 0.05 else "")
            elif w["km"] >= 0.05:
                L.append(f"평균 {w['km'] / (minutes / 60):.1f}km/h")
            if w["hr"]:
                L.append(f"심박 {w['hr']}")
            lines = [head, "· " + " · ".join(x for x in L if x)]
            news: list[str] = []
            if w["run"]:
                before = R.all_runs()
                before_total, before_top = R.total(), R.longest()
                if not R.add(w["day"], w["km"], minutes, "shealth", "sh:" + w["id"], hm=w["hm"],
                             hr=w["hr"] or None, steps=w["steps"] or None, kcal=w["kcal"] or None):
                    continue
                if q:
                    continue
                from .records import tagline, trim
                new = {"day": w["day"].isoformat(), "hm": w["hm"], "km": w["km"], "minutes": minutes,
                       "hr": w["hr"], "steps": w["steps"], "kcal": w["kcal"]}
                news = trim(R.records(before, new) + R.after_record(before_total, before_top, w["day"]))
                s = R.summary(w["day"])
                lines.append(f"· 오늘 {s['오늘km']:.2f}km" + (f"({s['오늘번']}번)" if s["오늘번"] > 1 else "")
                             + f" · 이번 주 {s['주회']}/3회 · 이번 달 {s['달km']:.1f}km · 누적 {s['누적']:.1f}km")
                lines.append(tagline(R.all_runs(), new, w["day"]))
            elif w["kind"] in ("WALKING", "HIKING"):
                # 걷기 기록실(파라님 9/28 「걷기도 기록 재 줘」)
                from .records import trim, evaluate
                new = {"day": w["day"].isoformat(), "hm": w["hm"], "km": w["km"], "minutes": minutes,
                       "hr": w["hr"], "steps": w["steps"], "kcal": w["kcal"]}
                before = self.walking.all()
                if not self.walking.add(new, "sh:" + w["id"]) or q:
                    continue
                news = trim(evaluate(before, new, "걷기"))
                today = [x for x in self.walking.all() if x["day"] == new["day"]]
                lines.append(f"· 오늘 걷기 {sum(x['km'] for x in today):.2f}km" + (f"({len(today)}번)" if len(today) > 1 else "")
                             + f" · 걷기 누적 {sum(x['km'] for x in self.walking.all()):.1f}km")
            elif q:
                continue
            if not q and (w["run"] or w["kind"] in ("WALKING", "HIKING")):
                self._auto_done(w["day"])
            text = "\n".join(lines)
            if news:
                text += "\n\n" + "\n".join(news)
            text += "\n\n" + random.choice(PRAISE_BIG if any(n.startswith(("🏆", "⚡", "🏅", "🎉", "⚾")) for n in news) else PRAISE)
            self._send(text)
        self._steps_sync(now, quiet)

    @property
    def walking(self):
        if not hasattr(self, "_walking"):
            from .walking import Walking
            self._walking = Walking(self.store)
        return self._walking

    def _steps_sync(self, now: datetime, quiet: bool = False) -> None:
        """하루 걸음 — 오늘은 만보·2만보 넘는 순간 축하, 어제는 09시 뒤 첫 동기화에 결산 한 통."""
        from datetime import timedelta
        from . import shealth
        from .walking import live, settle_text
        W, today = self.walking, now.date()
        yday = today - timedelta(days=1)
        try:
            got = shealth.fetch_steps([today, yday])
        except Exception as exc:
            log.warning("걸음 가져오기 실패: %s", exc)
            return
        if yday in got:
            W.set_steps(yday, got[yday])
        if today in got:
            old = W.set_steps(today, got[today])
            if not quiet:
                for t in live(W.steps(), today, old, got[today]):
                    self._send(t)
                if got[today] >= 10000:
                    self._auto_done(today)
        R = self.running
        # 마지막 업로드가 오늘 자정 전이면 어제 걸음은 덜 찬 숫자다 — 결산을 미룬다(9/29 25,316보가 20:56 까지 치였다)
        try:
            last = shealth.latest_upload()
        except Exception as exc:
            log.warning("마지막 업로드 시각 못 봄: %s", exc)
            last = None
        midnight = datetime.combine(today, datetime.min.time(), tzinfo=now.tzinfo) if now.tzinfo else None
        fresh = last is not None and (midnight is None or last >= midnight)
        # Health Sync 는 새 운동·일별 요약이 생길 때만 올린다 — 몇 시간 조용한 건 정상(9/30 「3시간째」 거짓 경보).
        # 진짜 멈춤 = 오전 10시가 지났는데 자정 뒤 올린 게 하나도 없음(어제 일별 걸음이 안 옴).
        if not quiet and last is not None and 10 <= now.hour < 22 and not fresh:
            if R.state("동기화경보") != today.isoformat():
                R.set_state("동기화경보", today.isoformat())
                self._send("⚠️ 어제 걸음이 아직 안 들어와요\n· Health Sync 앱을 열어 「동기화」 한 번\n· 폰 설정 → 앱 → Health Sync → 배터리 「제한 없음」")
        if not quiet and fresh and now.hour >= 9 and R.state("걸음결산") != yday.isoformat() and yday.isoformat() in W.steps():
            R.set_state("걸음결산", yday.isoformat())
            self._send(settle_text(W.steps(), yday))

    def _quote_drop(self, now: datetime) -> bool:
        """명언 카드를 그려서 보낸다. Pillow 나 한글 폰트가 없으면 False."""
        if not self.content.quotes:
            return False

        rng = self._interval_rng("quote", now)
        # 30개를 다 돌기 전에 같은 명언이 다시 나오지 않게 순환시킨다
        unseen = set(self.store.unseen("quote", [q["text"] for q in self.content.quotes]))
        pool = [q for q in self.content.quotes if q["text"] in unseen] or self.content.quotes
        quote = rng.choice(pool)

        image = render_quote(quote["text"], quote.get("source"), rng)
        if image is None:
            return False

        try:
            msg = self.tg.send_photo(self.cfg.channel_id, image, caption=None)
        except TelegramError as exc:
            log.error("명언 카드 발행 실패: %s", exc)
            return False

        self._log_sent("명언카드", msg, quote["text"].replace("\n", " "))
        self.store.mark_seen("quote", quote["text"])
        return True

    def _video_drop(self, now: datetime) -> bool:
        rng = self._interval_rng("video", now)
        try:
            video = self.feeds.pick(rng, self.store)
        except Exception as exc:
            log.warning("피드 조회 실패: %s", exc)
            return False

        if not video:
            return False

        rng2 = self._interval_rng("vcaption", now)
        card = self.content.pick(self.content.photo_captions, rng2)
        hook = card["text"] if card else "남들은 오늘도 하고 있습니다."

        # 링크만 보낸다 — 영상을 재업로드하지 않는다. 미리보기는 텔레그램이 붙인다.
        text = f"{hook}\n\n▶️ {video.title}\n{video.channel}\n\n{video.url}"
        msg = self._send(text, disable_web_page_preview=False)
        if msg:
            self.store.mark_seen("video", video.video_id)
            return True
        return False

    def _photo_drop(self, now: datetime) -> bool:
        """사진에 명언을 합성해 한 장으로 낸다. 캡션(출처 줄)은 붙이지 않는다.

        합성이 안 되면(Pillow/폰트 없음, 다운로드 실패 등) 원본 사진 + 캡션으로
        조용히 대체한다 — 이 시간대가 아예 비는 것보다는 낫다.
        """
        rng = self._interval_rng("photo", now)
        caption_card = self.content.pick(self.content.photo_captions, rng)
        caption = caption_card["text"] if caption_card else "오늘도 하나만."

        photo = self.photos.fetch(self.cfg.photo_query, rng, self.store) if self.photos else None
        if photo is None:
            return False

        composited = None
        raw = photo.load_bytes(self.tg)
        if raw is not None:
            composited = render_photo_quote(raw, caption, rng)

        try:
            if composited is not None:
                msg = self.tg.send_photo(self.cfg.channel_id, composited)
            else:
                # 합성 실패 폴백 — 원본 사진 그대로, 캡션은 텍스트로 얹는다
                full = f"{caption}\n\n{photo.credit}" if photo.credit else caption
                msg = self.tg.send_photo(self.cfg.channel_id, photo.ref, caption=full)
        except TelegramError as exc:
            log.error("사진 발행 실패: %s", exc)
            return False

        self._log_sent("사진", msg, caption)
        if photo.key:
            self.store.mark_seen("photo", photo.key)
            if getattr(self.photos, "name", "") == "chain":
                self.store.mark_photo_used(photo.key)
        return True

    def _text_drop(self, now: datetime) -> None:
        rng = self._interval_rng("photo", now)
        card = self.content.pick(self.content.photo_captions, rng)
        self._send(f"{card['text'] if card else '오늘도 하나만.'}\n\n💪")

    def youtube_nudge(self, now: datetime, slot: str) -> None:
        """유튜브 루틴 자극 메시지. 하루 2회(07:00/19:30). 접두사는 실제
        발행 시각을 그대로 찍는다 — 슬롯이 바뀌어도 시각을 하드코딩하지 않는다."""
        if not self.content.youtube_nudges:
            log.warning("유튜브 자극 문구 재고가 비어 있습니다")
            return

        unseen = self.store.unseen("youtube_nudge", self.content.youtube_nudges)
        rng = self._rng(f"youtube_nudge:{slot}", now)
        text = rng.choice(unseen or self.content.youtube_nudges)
        msg = self._send(f"🎬 {now:%H:%M} 유튜브 루틴\n\n{text}")
        if msg:
            self.store.mark_seen("youtube_nudge", text)

    def youtube_nudge_morning(self, now: datetime) -> None:
        self.youtube_nudge(now, "morning")

    def youtube_nudge_evening(self, now: datetime) -> None:
        self.youtube_nudge(now, "evening")

    def morning_mission(self, now: datetime) -> None:
        mission = self.content.mission_for(self._today(now), self._week_rotation(now))
        if not mission:
            log.warning("미션 재고가 비어 있습니다")
            return
        text = self.content.render_mission(mission, self._today(now), self._d_index(now))
        self._send(text)

    def hyrox_wod(self, now: datetime) -> None:
        """매일 저녁 6시, 헬스장용 하이록스 WOD.

        1km 달리기와 근력 스테이션을 번갈아 배치한다 (러닝 → 스테이션 → 러닝 → …).
        러닝 횟수는 HYROX_RUNS(기본 3)만큼, 스테이션은 재고를 다 쓸 때까지 안 겹치게 순환한다.
        """
        pool_size = len(self.content.hyrox)
        if not pool_size:
            log.warning("하이록스 스테이션 재고가 비어 있습니다")
            return
        n = min(self.cfg.hyrox_runs, pool_size)

        rng = self._rng("hyrox", now)
        unseen = set(self.store.unseen("hyrox", [s["name"] for s in self.content.hyrox]))
        pool = [s for s in self.content.hyrox if s["name"] in unseen] or self.content.hyrox
        if len(pool) < n:
            pool = self.content.hyrox
        stations = rng.sample(pool, n)

        self._send(self.content.render_hyrox(stations, self._d_index(now)))
        for station in stations:
            self.store.mark_seen("hyrox", station["name"])

    def quick_fix(self, now: datetime) -> None:
        rng = self._rng("quickfix", now)
        # 수/일요일은 270kcal 카드, 나머지는 귀찮음 응급처치
        if now.weekday() in (2, 6) and self.content.kcal_cards:
            card = self.content.pick(self.content.kcal_cards, rng)
            self._send(self.content.render_kcal(card))
            return
        card = self.content.pick(self.content.quick_fixes, rng)
        if card:
            self._send(self.content.render_quick_fix(card))

    def quiz(self, now: datetime) -> None:
        rng = self._rng("quiz", now)
        q = self.content.pick(self.content.quizzes, rng)
        if not q:
            return
        try:
            self.tg.send_quiz(
                self.cfg.channel_id, q["question"], q["options"], q["correct"], q["explanation"]
            )
        except TelegramError as exc:
            log.error("퀴즈 발행 실패: %s", exc)

    def night_checkin(self, now: datetime) -> None:
        """밤 인증 회수. 3일에 한 번은 투표, 나머지는 인라인 버튼.

        solo_mode 에서는 투표를 쓰지 않는다 — 혼자 하는 익명 투표는 의미가 없다.

        버튼은 텔레그램 "리액션"이 아니라 진짜 인라인 키보드다. 리액션은 봇에게
        익명 총계로만 오지만, 인라인 버튼은 콜백에 누른 사람의 user_id 가 그대로
        온다 — 그래서 채널에서 바로 눌러도 개인 스트릭이 정확히 기록된다
        (commands.py 의 콜백 핸들러 참고).
        """
        d = self._d_index(now)

        milestone = MILESTONES.get(d)
        if milestone:
            self._send(f"🎉 D+{d}\n\n{milestone}\n\n💪")
            return

        if not self.cfg.solo_mode and d % 3 == 0:
            try:
                msg = self.tg.send_poll(
                    self.cfg.channel_id,
                    "오늘 어디까지 하셨나요?",
                    ["🟢 귀찮음 모드", "🟡 보통 모드", "🔴 여유 모드", "😮‍💨 오늘은 패스"],
                )
                poll = msg.get("poll", {})
                if poll.get("id"):
                    self.store.record_poll(poll["id"], self._today(now), poll)
                return
            except TelegramError as exc:
                log.error("투표 발행 실패: %s", exc)

        if self.cfg.solo_mode and self.cfg.owner_id:
            # 파라님 9/28 「필요 없는?」 — 버튼 대신 삼성헬스로 자동 판정(운동 한 번 또는 만보)
            self._auto_checkin_card(now)
            return

        lines = ["🌙 오운완 체크", "", "오늘 미션, 하셨나요?", "", "아래 버튼 하나만 눌러주세요."]

        if not self.cfg.solo_mode and self.member_count() >= MIN_MEMBERS_FOR_STATS:
            week = self.store.week_summary(self._today(now))["reactions"].get("💪", 0)
            if week:
                lines += ["", f"이번 주 누적 💪 {week}회."]

        if self.cfg.solo_mode and self.cfg.owner_id:
            stats = self.store.stats(self.cfg.owner_id, self._today(now))
            if stats["streak"]:
                lines += ["", f"현재 연속 {stats['streak']}일 · 이번 주 {stats['week']}/7일"]

        today_iso = self._today(now).isoformat()
        keyboard = {
            "inline_keyboard": [[
                {"text": "💪 했다", "callback_data": f"checkin:done:{today_iso}"},
                {"text": "😮‍💨 오늘은 못 했다", "callback_data": f"checkin:skip:{today_iso}"},
            ]]
        }

        msg = self._send("\n".join(lines), reply_markup=keyboard)
        if msg:
            self.store.mark_seen("checkin_msg", str(msg.get("message_id")))

    def _today_health(self, day) -> dict:
        iso = day.isoformat()
        runs = [r for r in self.running.all_runs() if r["day"] == iso]
        walks = [w for w in self.walking.all() if w["day"] == iso]
        return {"runs": runs, "walks": walks, "steps": self.walking.steps().get(iso, 0)}

    def run_nag(self, now: datetime) -> None:
        """3시간마다(깨어 있는 시간) — 오늘 달리기 없으면 한 마디(파라님 11/24 「주기 3시간마다. 자는 시간 빼고. 달리기 없으면 '달리기 안 하냐?' 멘트」)."""
        if self._today_health(self._today(now))["runs"]:
            return
        self._send("🏃 달리기 안 하냐?")

    def _auto_done(self, day) -> bool:
        """오늘 오운완 인정 — 달리기·걷기 운동 한 번 또는 만보. 인정되면 스트릭에 적는다(조용히)."""
        from .walking import GOAL
        h = self._today_health(day)
        if not (h["runs"] or h["walks"] or h["steps"] >= GOAL) or not self.cfg.owner_id:
            return False
        self.store.ensure_user(self.cfg.owner_id, "")
        self.store.record_done(self.cfg.owner_id, day)
        return True

    def _auto_checkin_card(self, now: datetime) -> None:
        from .walking import GOAL
        today = self._today(now)
        h = self._today_health(today)
        done = self._auto_done(today)
        bits = []
        if h["runs"]:
            bits.append(f"달리기 {sum(r['km'] for r in h['runs']):.2f}km" + (f"({len(h['runs'])}번)" if len(h["runs"]) > 1 else ""))
        if h["walks"]:
            bits.append(f"걷기 {sum(w['km'] for w in h['walks']):.2f}km")
        bits.append(f"{h['steps']:,}보")
        stats = self.store.stats(self.cfg.owner_id, today)
        if done:
            lines = ["🌙 오늘 오운완 ✅ (삼성헬스 자동 확인)", "", " · ".join(bits),
                     f"연속 {stats['streak']}일 · 이번 주 {stats['week']}/7일"]
        else:
            lines = ["🌙 오늘 오운완 — 아직", "", " · ".join(bits) + f" · 만보까지 {max(0, GOAL - h['steps']):,}",
                     "자정 전에 운동 한 번이나 만보를 채우면 자동으로 인정돼요"]
        self._send("\n".join(lines))

    def weekly_report(self, now: datetime) -> None:
        today = self._today(now)
        d = self._d_index(now)
        week_no = max(1, (d + 6) // 7)
        summary = self.store.week_summary(today)

        # 시즌 진행 게이지는 일수 기준 (체중은 개인 데이터라 채널에 공개하지 않는다)
        bar = progress_bar(d, self.cfg.season_days)

        lines = [
            f"📊 {self.cfg.season_name} · {week_no}주차 결산",
            "",
            f"{bar}  D+{d} / {self.cfg.season_days}",
            "",
        ]

        if self.cfg.solo_mode:
            lines += self._solo_week_lines(today)
        elif self.member_count() >= MIN_MEMBERS_FOR_STATS:
            tiers = summary["tiers"]
            total_votes = sum(tiers.values())
            lines += [f"이번 주 오운완  {summary['done_total']}회"]
            if total_votes:
                pct = {k: round(v * 100 / total_votes) for k, v in tiers.items()}
                lines += [
                    "",
                    "난이도 분포",
                    f"🟢 {pct['🟢']}%   🟡 {pct['🟡']}%   🔴 {pct['🔴']}%",
                    "",
                    "🟢가 제일 많습니다. 그게 정상이고, 그게 목표입니다.",
                ]
        else:
            lines += [
                "이번 주도 채널이 살아있었습니다.",
                "",
                "숫자는 아직 안 셉니다.",
                "지금은 며칠 했는지보다 안 그만두는 게 전부입니다.",
            ]

        nxt = " · ".join(f"{WEEKDAY_THEME[i][0][0]} {WEEKDAY_THEME[i][1]}" for i in range(7))
        lines += ["", "━━━━━━━━━━━", "", "다음 주 예고", nxt, "", "내일 아침 6:30에 뵙겠습니다."]

        self._send("\n".join(lines))

    def _solo_week_lines(self, today: date) -> list[str]:
        """혼자 쓰는 채널의 주간 결산 — 채널 집계 대신 본인 기록을 보여준다."""
        if not self.cfg.owner_id:
            return [
                "이번 주도 채널이 살아있었습니다.",
                "",
                "OWNER_USER_ID 를 설정하면 여기에 내 기록이 나옵니다.",
            ]

        stats = self.store.stats(self.cfg.owner_id, today)
        photos = self.store.count_photos(self.cfg.owner_id)

        lines = [
            f"이번 주   {stats['week']} / 7일",
            f"연속      {stats['streak']}일",
            f"최고 기록 {stats['best']}일",
            f"누적      {stats['total']}일",
        ]
        if photos:
            lines.append(f"모은 사진 {photos}장")

        lines.append("")
        if stats["week"] >= 5:
            lines.append("이 정도면 충분합니다. 다음 주도 이대로만.")
        elif stats["week"] >= 2:
            lines.append("빠진 날이 있어도 이번 주는 성공입니다.")
        else:
            lines.append("이번 주는 거의 못 했네요.\n그래도 채널은 안 나가셨습니다. 그거면 다음 주가 있습니다.")

        return lines

    def reset_day(self, now: datetime) -> None:
        """2주에 한 번, 스트릭 끊긴 사람을 위한 공식 사면."""
        self._send(
            "🔄 리셋 데이\n\n"
            "지난주에 며칠 빠지셨나요? 상관없습니다.\n"
            "오늘부터 다시 D+1입니다.\n\n"
            "이 채널엔 실패가 없습니다.\n"
            "멈춘 기간이 있고, 다시 시작한 날이 있을 뿐입니다.\n\n"
            "내일 아침 6:30에 뵙겠습니다."
        )
