"""키배 심판 디스코드 봇.

슬래시 명령어:
    /키배 상대 [주제]          - 키배 도전장 (상대가 수락하면 시작)
    /칸타 상대 [주제] [시간]    - 칸타 도전장 (수락하면 카운트다운 뒤 시작, 끝나면 자동 판정)
    /장애타 상대 [주제] [시간]  - 장애타 도전장 (욕설 실력으로 자동 판정)
    /근성타 상대 [주제] [시간]  - 근성타 도전장 (마지막까지 버티기로 자동 판정)
    /팀전 상대1 [상대2] [상대3] [팀원1] [팀원2] [주제] - 팀전 키배 바로 시작 (최대 3:3)
    /판결                      - 키배를 끝내고 판정
    /키배취소                  - 키배·칸타·도전장 취소
    /현황                      - 진행 중인 키배·도전장 상태
    /전적 [유저]               - 전적과 타입 누적 통계
    /랭킹                      - 서버 랭킹 TOP 10
    /기보                      - 최근 판결 기록
    /도움말                    - 명령어와 사용법
    /설정 ...                  - 서버 설정 (관리자 전용)
"""
from __future__ import annotations

import asyncio
import os
import re
import time
import traceback
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from ai_judge import (
    PROVIDER_DEFAULTS,
    AIConfig,
    AISide,
    AIVerdict,
    ai_judge,
    detect_provider as _detect_provider,
    resolve_config,
)
from judge import (
    Entry,
    JudgeRules,
    SideScore,
    StyleReport,
    Verdict,
    disqualification_summary,
    judge,
    past_hits,
    score_side,
    style_report,
)
from storage import GuildSettings, MatchRecord, PlayerResult, Storage

load_dotenv()

# 환경 변수에 AI 키가 있으면 기본으로 AI가 판정하고, 없으면 규칙 기반으로 판정한다.
# 서버 관리자가 /설정에서 넣은 서버 키가 있으면 그 키를 먼저 쓴다.
AI_CONFIG: AIConfig | None = resolve_config()


def _ai_config_for(settings: GuildSettings) -> AIConfig | None:
    """서버 설정 기준으로 쓸 AI 설정을 고른다. 서버 키가 없으면 환경 변수 설정을 쓴다."""
    if settings.ai_api_key and settings.ai_provider in PROVIDER_DEFAULTS:
        base_url, default_model = PROVIDER_DEFAULTS[settings.ai_provider]
        model = settings.ai_model or default_model
        return AIConfig(settings.ai_provider, settings.ai_api_key, base_url, model)
    if AI_CONFIG is None:
        return None
    if settings.ai_model:
        return AIConfig(AI_CONFIG.provider, AI_CONFIG.api_key, AI_CONFIG.base_url, settings.ai_model)
    return AI_CONFIG


def _ai_config_for_guild(guild_id: int) -> AIConfig | None:
    return _ai_config_for(storage().get_settings(guild_id))


def _match_minutes() -> int:
    try:
        return max(1, int(os.getenv("MATCH_MINUTES", "30")))
    except ValueError:
        return 30


MATCH_MINUTES = _match_minutes()


def _match_minutes_for(guild_id: int) -> int:
    """서버 설정의 키배 제한 시간(분). 0이면 환경 변수 기본값을 쓴다."""
    minutes = storage().get_settings(guild_id).match_minutes
    return minutes if minutes > 0 else MATCH_MINUTES


COUNTDOWN_SECONDS = 3
KANTA_MAX_MINUTES = 10
MATCH_MAX_MINUTES = 120
HISTORY_LIMIT = 5
_KIND_LABELS = {"keybae": "키배", "kanta": "칸타", "jangae": "장애타", "geunseong": "근성타", "team": "팀전"}
# 타이머 모드 이름: 종류 -> 표시 문구
_TIMED_TITLES = {"kanta": "🔢 칸타", "jangae": "💢 장애타", "geunseong": "💪 근성타"}
# 판정 항목 표시: 이름 -> (이모지, 만점)
_CATEGORY_DISPLAY: dict[str, tuple[str, int]] = {
    "논리력": ("🧠", 25),
    "근거력": ("📎", 25),
    "반박력": ("🔁", 20),
    "태도": ("🙇", 20),
    "욕설력": ("🤬", 40),
    "화력": ("🔥", 30),
    "독창성": ("🎨", 20),
    "지속력": ("⏳", 40),
    "물량": ("🗨️", 30),
    "꾸준함": ("📈", 20),
    "성실도": ("✍️", 10),
}
TIMED_KINDS = ("kanta", "jangae", "geunseong")  # 카운트다운·제한 시간·자동 판정 모드
# 타이머 모드 중 남은 시간 안내: (남은 초, 표시 문구)
KANTA_NOTICES: tuple[tuple[int, str], ...] = ((60, "1분"), (30, "30초"), (10, "10초"))
CHALLENGE_TIMEOUT = 300  # 도전장 응답 대기 시간(초)
POLL_FIELD_NAME = "🗳️ 관전자 투표"

Player = discord.Member | discord.User


# ---------------------------------------------------------------------------
# 저장소 (처음 쓸 때 연다)
# ---------------------------------------------------------------------------

_storage: Storage | None = None


def storage() -> Storage:
    global _storage
    if _storage is None:
        _storage = Storage()
    return _storage


# ---------------------------------------------------------------------------
# 자료 구조
# ---------------------------------------------------------------------------

@dataclass
class Match:
    channel: discord.TextChannel | discord.Thread
    teams: tuple[tuple[Player, ...], tuple[Player, ...]]
    topic: str | None
    started_at: float
    ends_at: float
    kind: str = "keybae"  # "keybae" | "kanta" | "jangae" | "geunseong"
    team_battle: bool = False
    record_from: float = 0.0  # 이 시각 이후 메시지만 기록한다 (0이면 started_at)
    duration_minutes: int = 0  # 타이머 모드 진행 시간 (리매치 때 다시 쓴다)
    entries: dict[int, list[Entry]] = field(default_factory=dict)
    finished: bool = False
    timer: asyncio.Task[None] | None = None
    panel: discord.Message | None = None  # 칸타 카운트다운·시작 안내 메시지
    fallback_warned: bool = False  # 채널 권한 부족 안내를 이미 찍었는지
    fallback: Callable[..., Awaitable[object]] | None = None  # 채널에 직접 못 보낼 때 대신 보낼 응답

    def __post_init__(self) -> None:
        if not self.record_from:
            self.record_from = self.started_at
        for team in self.teams:
            for player in team:
                self.entries.setdefault(player.id, [])

    @property
    def participant_ids(self) -> set[int]:
        return {player.id for team in self.teams for player in team}

    def side_entries(self, side: int) -> list[Entry]:
        """한쪽 팀(또는 한 사람)의 발언을 시간순으로 모아 돌려준다."""
        combined: list[Entry] = []
        for player in self.teams[side]:
            combined.extend(self.entries.get(player.id, []))
        combined.sort(key=lambda entry: entry.at)
        return combined


@dataclass
class Challenge:
    channel: discord.TextChannel | discord.Thread
    challenger: Player
    opponent: Player
    kind: str  # "keybae" | "kanta" | "jangae" | "geunseong"
    topic: str | None
    minutes: int = 0  # 타이머 모드만 사용
    created_at: float = 0.0
    message: discord.Message | None = None
    resolved: bool = False

    @property
    def expires_at(self) -> float:
        return self.created_at + CHALLENGE_TIMEOUT


@dataclass
class Poll:
    """관전자 투표 상태."""

    participants: frozenset[int]
    label_a: str
    label_b: str
    votes: dict[int, int] = field(default_factory=dict)  # user_id -> 0 또는 1


# 채널 id -> 진행 중인 키배 / 대기 중인 도전장.
# 버튼 뷰는 discord.py가 메시지 id별로 붙잡아 두므로 따로 보관하지 않는다.
matches: dict[int, Match] = {}
challenges: dict[int, Challenge] = {}
# 채널 id -> 봇이 마지막으로 받은 채팅 시각 (/진단에서 쓴다)
_channel_message_at: dict[int, float] = {}

class KeybaeBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self) -> None:
        guild_id = os.getenv("GUILD_ID", "").strip()
        if guild_id:
            guild = discord.Object(id=int(guild_id))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            print(f"길드 {guild_id}에 명령어를 동기화했습니다.")
        else:
            await self.tree.sync()
            print("전역 명령어를 동기화했습니다. (Discord에 반영까지 시간이 걸릴 수 있습니다)")
        if AI_CONFIG is not None:
            print(f"AI 심판(환경 변수): 켜짐 ({AI_CONFIG.provider} · {AI_CONFIG.model})")
        else:
            print("AI 심판(환경 변수): 꺼짐. 서버 관리자가 /설정에서 AI 키를 넣으면 켜집니다.")


bot = KeybaeBot()


# ---------------------------------------------------------------------------
# 출력 도우미
# ---------------------------------------------------------------------------

def _clean(text: str) -> str:
    """한 줄로 정리하고 마크다운·멘션을 무력화한다."""
    text = re.sub(r"\s+", " ", text).strip()
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text))


def _shorten(text: str, limit: int) -> str:
    text = _clean(text)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _ai_text(text: str, limit: int) -> str:
    """AI가 쓴 글을 한 줄로 정리하고 멘션을 무력화한다."""
    text = re.sub(r"\s+", " ", text).strip()
    text = discord.utils.escape_mentions(text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _judge_mode_text(guild_id: int) -> str:
    config = _ai_config_for_guild(guild_id)
    return f"🤖 AI 심판 ({config.model})" if config else "⚙️ 규칙 기반 심판"


def _side_title(match: Match, side: int) -> str:
    letter = "A" if side == 0 else "B"
    if match.team_battle:
        names = ", ".join(player.display_name for player in match.teams[side])
        return f"{letter}팀 ({names})"
    return match.teams[side][0].display_name


def _side_mentions(match: Match, side: int) -> str:
    return ", ".join(player.mention for player in match.teams[side])


def _side_ai_name(match: Match, side: int) -> str:
    if match.team_battle:
        letter = "A" if side == 0 else "B"
        names = ", ".join(player.display_name for player in match.teams[side])
        return f"{letter}팀({names})"
    return match.teams[side][0].display_name


def _winner_head(match: Match, side: int) -> str:
    if match.team_battle:
        letter = "A" if side == 0 else "B"
        return f"🏆 **{letter}팀 ({_side_mentions(match, side)}) 승리!**"
    return f"🏆 **{match.teams[side][0].mention} 승리!**"


def _versus_text(match: Match) -> str:
    if match.team_battle:
        return (
            f"**A팀** {_side_mentions(match, 0)}\n"
            f"**VS**\n"
            f"**B팀** {_side_mentions(match, 1)}"
        )
    return f"{match.teams[0][0].mention} **VS** {match.teams[1][0].mention}"


def _start_embed(match: Match) -> discord.Embed:
    topic = _shorten(match.topic, 200) if match.topic else "자유 주제"
    if match.team_battle:
        rule = "이제 이 채널에서 참가자들의 발언을 모두 기록합니다. 끝났으면 누구나 `/판결`을 입력하면 됩니다."
    else:
        rule = (
            "이제 이 채널에서 두 사람의 발언을 모두 기록합니다.\n"
            "주장과 근거를 남겨 보세요. 끝났으면 누구나 `/판결`을 입력하면 됩니다."
        )
    embed = discord.Embed(
        title="⚔️ 팀전 개시!" if match.team_battle else "⚔️ 키배 개시!",
        description=f"{_versus_text(match)}\n**주제:** {topic}\n\n{rule}",
        color=discord.Color.red(),
    )
    embed.add_field(
        name="마감",
        value=f"<t:{int(match.ends_at)}:R> (<t:{int(match.ends_at)}:t>)",
        inline=True,
    )
    embed.add_field(name="취소", value="참가자는 `/키배취소`", inline=True)
    embed.set_footer(
        text=f"{_judge_mode_text(_guild_id_of(match.channel))} · 욕설·인신공격·도배는 감점됩니다."
    )
    return embed


def _challenge_embed(challenge: Challenge) -> discord.Embed:
    topic = _shorten(challenge.topic, 200) if challenge.topic else "자유 주제"
    if challenge.kind == "kanta":
        title = "🔢 칸타 도전장!"
        mode = f"칸타 · {challenge.minutes}분 카운트 타자"
        rule = (
            f"{challenge.opponent.mention}이(가) **수락**을 누르면 3-2-1 카운트다운 뒤 시작합니다. "
            "시간이 끝나면 자동으로 판정합니다.\n"
            "**칸타 규칙:** 욕설은 허용(감점 없음) · 과거 언급은 금지(어기면 즉시 실격)"
        )
        color = discord.Color.blurple()
    elif challenge.kind == "jangae":
        title = "💢 장애타 도전장!"
        mode = f"장애타 · {challenge.minutes}분 욕설 실력 겨루기"
        rule = (
            f"{challenge.opponent.mention}이(가) **수락**을 누르면 3-2-1 카운트다운 뒤 시작합니다. "
            "시간이 끝나면 자동으로 판정합니다.\n"
            "**장애타 규칙:** 욕설 허용(감점 없음) · 욕설을 얼마나 잘하는지(욕설력·화력·독창성·성실도)로 판정"
        )
        color = discord.Color.dark_magenta()
    elif challenge.kind == "geunseong":
        title = "💪 근성타 도전장!"
        mode = f"근성타 · {challenge.minutes}분 마지막까지 버티기"
        rule = (
            f"{challenge.opponent.mention}이(가) **수락**을 누르면 3-2-1 카운트다운 뒤 시작합니다. "
            "시간이 끝나면 자동으로 판정합니다.\n"
            "**근성타 규칙:** 정해진 시간 동안 말을 끊지 않고 마지막까지 버티는 쪽이 이깁니다"
        )
        color = discord.Color.teal()
    else:
        title = "⚔️ 키배 도전장!"
        mode = f"키배 · 최대 {_match_minutes_for(_guild_id_of(challenge.channel))}분"
        rule = (
            f"{challenge.opponent.mention}이(가) **수락**을 누르면 바로 시작합니다. "
            "끝났으면 누구나 `/판결`을 입력합니다."
        )
        color = discord.Color.red()
    embed = discord.Embed(
        title=title,
        description=(
            f"{challenge.challenger.mention} **→** {challenge.opponent.mention}\n"
            f"**주제:** {topic}\n"
            f"**방식:** {mode}\n\n"
            f"{rule}"
        ),
        color=color,
    )
    embed.add_field(
        name="응답 기한",
        value=f"<t:{int(challenge.expires_at)}:R> 안에 응답",
        inline=True,
    )
    embed.set_footer(
        text=f"{_judge_mode_text(_guild_id_of(challenge.channel))} · 상대만 수락/거절 · 도전자만 취소"
    )
    return embed


def _challenge_status_embed(challenge: Challenge) -> discord.Embed:
    topic = _shorten(challenge.topic, 200) if challenge.topic else "자유 주제"
    if challenge.kind == "kanta":
        mode = f"칸타 · {challenge.minutes}분"
    elif challenge.kind == "jangae":
        mode = f"장애타 · {challenge.minutes}분"
    elif challenge.kind == "geunseong":
        mode = f"근성타 · {challenge.minutes}분"
    else:
        mode = f"키배 · 최대 {_match_minutes_for(_guild_id_of(challenge.channel))}분"
    return discord.Embed(
        title="📋 도전장 대기 중",
        description=(
            f"{challenge.challenger.mention} **→** {challenge.opponent.mention}\n"
            f"**주제:** {topic}\n"
            f"**방식:** {mode}\n"
            f"**만료:** <t:{int(challenge.expires_at)}:R>\n"
            f"{challenge.opponent.mention}의 수락을 기다리는 중입니다."
        ),
        color=discord.Color.orange(),
    )


def _accepted_embed(challenge: Challenge) -> discord.Embed:
    return discord.Embed(
        title="✅ 도전 수락!",
        description=f"{challenge.opponent.mention}이(가) 도전을 수락했습니다. 곧 시작합니다!",
        color=discord.Color.green(),
    )


def _declined_embed(challenge: Challenge) -> discord.Embed:
    return discord.Embed(
        title="❌ 도전 거절",
        description=f"{discord.utils.escape_markdown(challenge.opponent.display_name)}이(가) 도전을 거절했습니다.",
        color=discord.Color.dark_red(),
    )


def _expired_embed() -> discord.Embed:
    return discord.Embed(
        title="⌛ 도전 만료",
        description="제한 시간 안에 응답이 없어 도전장이 만료되었습니다.",
        color=discord.Color.dark_gray(),
    )


def _cancelled_challenge_embed() -> discord.Embed:
    return discord.Embed(
        title="🛑 도전 취소됨",
        description="도전장이 취소되었습니다.",
        color=discord.Color.dark_gray(),
    )


def _countdown_embed(match: Match, number: int) -> discord.Embed:
    topic = _shorten(match.topic, 200) if match.topic else "자유 주제"
    return discord.Embed(
        title=f"{_TIMED_TITLES.get(match.kind, '🔢 칸타')} 카운트다운",
        description=(
            f"# {number}\n"
            f"{_versus_text(match)}\n"
            f"**주제:** {topic}\n\n"
            "곧 시작합니다. 시작 신호가 나오면 바로 타자를 치세요!"
        ),
        color=discord.Color.orange(),
    )


def _kanta_start_embed(match: Match, minutes: int) -> discord.Embed:
    topic = _shorten(match.topic, 200) if match.topic else "자유 주제"
    if match.kind == "jangae":
        title = "💢 장애타 시작!"
        body = (
            f"지금부터 **{minutes}분** 동안 욕설 실력을 겨룹니다. 시간이 끝나면 봇이 **컷!**을 외치고 바로 판정합니다.\n"
            "끝나기 전에는 `/판결`로 판정할 수 없습니다.\n\n"
            "**장애타 규칙:** 욕설은 허용(감점 없음) · 욕설을 얼마나 잘하는지(욕설력·화력·독창성·성실도)로 판정"
        )
        footer_rule = "욕설 실력으로 판정"
    elif match.kind == "geunseong":
        title = "💪 근성타 시작!"
        body = (
            f"지금부터 **{minutes}분** 동안 버팁니다. 시간이 끝나면 봇이 **컷!**을 외치고 바로 판정합니다.\n"
            "끝나기 전에는 `/판결`로 판정할 수 없습니다.\n\n"
            "**근성타 규칙:** 정해진 시간 동안 말을 끊지 않고 마지막까지 버티는 쪽이 이깁니다"
        )
        footer_rule = "마지막까지 버티기로 판정"
    else:
        title = "🔔 칸타 시작!"
        body = (
            f"지금부터 **{minutes}분** 동안 타자를 칩니다. 시간이 끝나면 봇이 **컷!**을 외치고 바로 판정합니다.\n"
            "끝나기 전에는 `/판결`로 판정할 수 없습니다.\n\n"
            "**칸타 규칙:** 욕설은 허용(감점 없음) · 과거 언급(아까, 지난번, 예전 등)은 금지(어기면 즉시 실격)"
        )
        footer_rule = "욕설 허용 · 과거 언급 실격"
    embed = discord.Embed(
        title=title,
        description=(
            f"{_versus_text(match)}\n"
            f"**주제:** {topic}\n\n"
            f"{body}"
        ),
        color=discord.Color.green(),
    )
    embed.add_field(
        name="마감",
        value=f"<t:{int(match.ends_at)}:R> (<t:{int(match.ends_at)}:t>)",
        inline=True,
    )
    embed.add_field(name="중단", value="참가자는 `/키배취소`", inline=True)
    embed.set_footer(text=f"{_judge_mode_text(_guild_id_of(match.channel))} · {footer_rule}")
    return embed


def _kanta_cancelled_embed(match: Match) -> discord.Embed:
    label = _KIND_LABELS.get(match.kind, "칸타")
    return discord.Embed(
        title=f"🛑 {label} 취소됨",
        description=f"참가자가 {label}를 취소했습니다. 판정하지 않습니다.",
        color=discord.Color.dark_gray(),
    )


def _style_summary(style: StyleReport) -> str:
    if style.dominant is None:
        return "➖ 판독 불가 (논리·공격 신호 없음)"
    if style.dominant == "mixed":
        return "🔀 혼합형 (칸타(논리타)와 장애타가 팽팽)"
    if style.dominant == "kanta":
        return f"🧠 칸타(논리타) 우세 ({style.dominant_percent}%)"
    return f"💢 장애타 우세 ({style.dominant_percent}%)"


def _side_field_value(side: SideScore, ai_side: AISide | None = None, *, jangae: bool = False) -> str:
    c = ai_side.categories if ai_side is not None else side.categories
    total = ai_side.total if ai_side is not None else side.total
    lines: list[str] = []
    if side.disqualified:
        lines.append("🚫 **실격** — 과거 언급 금지 위반")
        lines.append("")
    for label, value in c.items():
        emoji, maximum = _CATEGORY_DISPLAY.get(label, ("•", 0))
        lines.append(f"{emoji} {label} **{value:.1f}**/{maximum}")
    lines.append("")
    if side.message_count == 0:
        lines.append("총점 **0.0점** · 발언 없음 (기권)")
    else:
        lines.append(
            f"총점 **{total:.1f}점** · 발언 {side.message_count}개 · {side.char_count}자"
        )
        st = side.style
        lines.append(f"🔎 타입: {_style_summary(st)}")
        lines.append(
            f"🧠 칸타(논리타) {st.kanta}타 · 💢 장애타 {st.jangae}타 · ➖ 중립 {st.neutral}타"
        )
        if st.kanta_line:
            lines.append(f"💬 대표 논리타: \"{_shorten(st.kanta_line, 80)}\"")
        if st.jangae_line:
            lines.append(f"💥 대표 장애타: \"{_shorten(st.jangae_line, 80)}\"")
    best_line = ai_side.best_line if ai_side is not None and ai_side.best_line else side.best_line
    if best_line:
        lines.append(f"💬 베스트 발언: \"{_shorten(best_line, 90)}\"")
    if ai_side is None and side.notes:
        prefix = "📝 " if jangae else "⚠️ 감점: "
        lines.append(prefix + ", ".join(side.notes))
    return "\n".join(lines)


def _verdict_embed(
    match: Match,
    verdict: Verdict,
    ai: AIVerdict | None = None,
    ai_failed: bool = False,
) -> discord.Embed:
    winner = ai.winner if ai is not None else verdict.winner
    summary = _ai_text(ai.summary, 800) if ai is not None else verdict.summary
    margin = ai.margin if ai is not None else verdict.margin

    if winner == "tie":
        head = "🤝 **무승부**"
        marks = ("🤝", "🤝")
    elif winner == "a":
        head = _winner_head(match, 0)
        marks = ("🏆", "💀")
    else:
        head = _winner_head(match, 1)
        marks = ("💀", "🏆")

    topic = _shorten(match.topic, 200) if match.topic else "자유 주제"
    elapsed = max(1, round((time.time() - match.started_at) / 60))
    total_messages = verdict.a.message_count + verdict.b.message_count

    description = (
        f"**주제:** {topic}\n"
        f"{head} {summary}\n"
        f"점수 차이: **{margin:.1f}점**"
    )
    if ai is not None and ai.highlight:
        description += f"\n🎯 한 방: {_ai_text(ai.highlight, 250)}"

    kind_label = _KIND_LABELS.get(match.kind, "키배")
    title = f"⚖️ {kind_label} 판결 · 🤖 AI 심판" if ai is not None else f"⚖️ {kind_label} 판결"
    is_jangae = match.kind == "jangae"
    embed = discord.Embed(
        title=title,
        description=description,
        color=discord.Color.gold(),
    )
    embed.add_field(
        name=f"{marks[0]} {_side_title(match, 0)}",
        value=_side_field_value(verdict.a, ai.a if ai is not None else None, jangae=is_jangae),
        inline=False,
    )
    embed.add_field(
        name=f"{marks[1]} {_side_title(match, 1)}",
        value=_side_field_value(verdict.b, ai.b if ai is not None else None, jangae=is_jangae),
        inline=False,
    )
    if ai is not None:
        footer = (
            f"🤖 AI 심판 ({ai.model}) · 타입 판독은 규칙 기반 · "
            f"발언 {total_messages}개 · {elapsed}분 진행 · 재미로만 봐 주세요"
        )
    else:
        footer = f"발언 {total_messages}개 · {elapsed}분 진행 · 규칙 기반 판정이라 재미로만 봐 주세요"
    if ai_failed:
        footer += " · ⚠️ AI 판정 실패로 규칙 기반 대체"
    embed.set_footer(text=footer)
    return embed


def _settings_embed(settings: GuildSettings) -> discord.Embed:
    record = f"<#{settings.record_channel_id}>" if settings.record_channel_id else "꺼짐"
    banned = ", ".join(settings.banned_words) if settings.banned_words else "없음"
    ai = _ai_config_for(settings)
    if ai is None:
        ai_text = "꺼짐 (규칙 기반)"
    elif settings.ai_api_key:
        ai_text = f"서버 키 사용 ({ai.provider} · {ai.model})"
    else:
        ai_text = f"환경 변수 키 사용 ({ai.provider} · {ai.model})"
    embed = discord.Embed(title="⚙️ 서버 설정", color=discord.Color.blurple())
    embed.add_field(name="기록 채널", value=record, inline=True)
    embed.add_field(name="칸타 기본 시간", value=f"{settings.kanta_minutes}분", inline=True)
    embed.add_field(name="장애타 기본 시간", value=f"{settings.jangae_minutes}분", inline=True)
    embed.add_field(name="근성타 기본 시간", value=f"{settings.geunseong_minutes}분", inline=True)
    embed.add_field(
        name="키배 제한 시간",
        value=(
            f"{settings.match_minutes}분"
            if settings.match_minutes > 0
            else f"기본 {MATCH_MINUTES}분"
        ),
        inline=True,
    )
    embed.add_field(
        name="욕설·금지어 감점",
        value=f"1회당 {settings.profanity_penalty:g}점",
        inline=True,
    )
    embed.add_field(name="금지어", value=banned[:1000], inline=False)
    embed.add_field(name="AI 심판", value=ai_text, inline=False)
    embed.set_footer(
        text="바꾸려면 /설정에 값을 넣어 다시 불러 주세요. (관리자 전용 · AI 키 값은 표시하지 않습니다)"
    )
    return embed


def _status_embed(match: Match) -> discord.Embed:
    guild_id = _guild_id_of(match.channel)
    rules = _rules_for_guild(
        guild_id,
        kanta=match.kind == "kanta",
        jangae=match.kind == "jangae",
        geunseong=match.kind == "geunseong",
        window_start=match.started_at,
        window_end=match.ends_at,
    )
    now = time.time()
    if match.kind in TIMED_KINDS:
        title = f"📋 {_KIND_LABELS[match.kind]} 현황"
        state = "시작 대기 중" if now < match.record_from else "진행 중"
    else:
        title = "📋 팀전 현황" if match.team_battle else "📋 키배 현황"
        state = "진행 중"
    topic = _shorten(match.topic, 200) if match.topic else "자유 주제"
    embed = discord.Embed(
        title=title,
        description=(
            f"{_versus_text(match)}\n"
            f"**주제:** {topic}\n"
            f"**상태:** {state} · 마감 <t:{int(match.ends_at)}:R>"
        ),
        color=discord.Color.blurple(),
    )
    for side in (0, 1):
        score = score_side(match.side_entries(side), rules)
        lines = [f"발언 **{score.message_count}개** · 현재 규칙 점수 **{score.total:.1f}점**"]
        if score.disqualified:
            lines.insert(0, "🚫 과거 언급으로 실격 상태")
        if score.message_count:
            st = score.style
            lines.append(f"🔎 타입: {_style_summary(st)}")
            lines.append(
                f"🧠 칸타(논리타) {st.kanta}타 · 💢 장애타 {st.jangae}타 · ➖ 중립 {st.neutral}타"
            )
        embed.add_field(name=_side_title(match, side), value="\n".join(lines), inline=False)
    embed.set_footer(text=f"{_judge_mode_text(guild_id)} · 최종 판정은 끝난 뒤에 나옵니다")
    return embed


# ---------------------------------------------------------------------------
# 버튼 뷰
# ---------------------------------------------------------------------------

class ChallengeView(discord.ui.View):
    """도전장의 수락·거절·취소 버튼."""

    def __init__(self, challenge: Challenge) -> None:
        super().__init__(timeout=CHALLENGE_TIMEOUT)
        self.challenge = challenge
        self.accept_button = discord.ui.Button(
            label="수락", style=discord.ButtonStyle.success, emoji="✅"
        )
        self.accept_button.callback = self._accept
        self.decline_button = discord.ui.Button(
            label="거절", style=discord.ButtonStyle.danger, emoji="❌"
        )
        self.decline_button.callback = self._decline
        self.cancel_button = discord.ui.Button(
            label="취소", style=discord.ButtonStyle.secondary, emoji="🛑"
        )
        self.cancel_button.callback = self._cancel
        self.add_item(self.accept_button)
        self.add_item(self.decline_button)
        self.add_item(self.cancel_button)

    def _active(self) -> bool:
        c = self.challenge
        return not c.resolved and challenges.get(c.channel.id) is c

    async def _accept(self, interaction: discord.Interaction) -> None:
        c = self.challenge
        if not self._active():
            await interaction.response.send_message("이미 처리된 도전장입니다.", ephemeral=True)
            return
        if interaction.user.id != c.opponent.id:
            await interaction.response.send_message("도전받은 상대만 수락할 수 있습니다.", ephemeral=True)
            return
        c.resolved = True
        challenges.pop(c.channel.id, None)
        self.stop()
        await interaction.response.edit_message(embed=_accepted_embed(c), view=None)
        await _begin_from_challenge(c, interaction)

    async def _decline(self, interaction: discord.Interaction) -> None:
        c = self.challenge
        if not self._active():
            await interaction.response.send_message("이미 처리된 도전장입니다.", ephemeral=True)
            return
        if interaction.user.id != c.opponent.id:
            await interaction.response.send_message("도전받은 상대만 거절할 수 있습니다.", ephemeral=True)
            return
        c.resolved = True
        challenges.pop(c.channel.id, None)
        self.stop()
        await interaction.response.edit_message(embed=_declined_embed(c), view=None)

    async def _cancel(self, interaction: discord.Interaction) -> None:
        c = self.challenge
        if not self._active():
            await interaction.response.send_message("이미 처리된 도전장입니다.", ephemeral=True)
            return
        if interaction.user.id != c.challenger.id:
            await interaction.response.send_message("도전자만 취소할 수 있습니다.", ephemeral=True)
            return
        c.resolved = True
        challenges.pop(c.channel.id, None)
        self.stop()
        await interaction.response.edit_message(embed=_cancelled_challenge_embed(), view=None)

    async def on_timeout(self) -> None:
        c = self.challenge
        if not self._active():
            return
        c.resolved = True
        challenges.pop(c.channel.id, None)
        if c.message is not None:
            try:
                await c.message.edit(embed=_expired_embed(), view=None)
            except discord.HTTPException:
                pass


class VerdictView(discord.ui.View):
    """판정 메시지 아래 버튼: 관전자 투표 2개와 (1:1이면) 리매치 버튼."""

    def __init__(self, poll: Poll, match: Match) -> None:
        super().__init__(timeout=None)
        self.poll = poll
        self.match = match
        self.vote_buttons: list[discord.ui.Button] = []
        self.rematch_button: discord.ui.Button | None = None

        for side, label in ((0, poll.label_a), (1, poll.label_b)):
            button = discord.ui.Button(
                label=f"{'🅰️' if side == 0 else '🅱️'} {label}"[:80],
                style=discord.ButtonStyle.primary if side == 0 else discord.ButtonStyle.secondary,
            )
            button.callback = self._vote_callback(side)
            self.vote_buttons.append(button)
            self.add_item(button)

        if not match.team_battle:
            rematch = discord.ui.Button(
                label="리매치", emoji="🔁", style=discord.ButtonStyle.success
            )
            rematch.callback = self._rematch_callback
            self.rematch_button = rematch
            self.add_item(rematch)

    def _vote_callback(self, side: int) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def callback(interaction: discord.Interaction) -> None:
            poll = self.poll
            if interaction.user.id in poll.participants:
                await interaction.response.send_message(
                    "참가자는 관전자 투표를 할 수 없습니다.", ephemeral=True
                )
                return
            poll.votes[interaction.user.id] = side
            label = poll.label_a if side == 0 else poll.label_b
            await interaction.response.send_message(
                f"🗳️ **{label}**에 투표했습니다. (바꿀 수 있습니다)", ephemeral=True
            )
            await _update_poll_embed(interaction, poll)

        return callback

    async def _rematch_callback(self, interaction: discord.Interaction) -> None:
        match = self.match
        if interaction.user.id not in match.participant_ids:
            await interaction.response.send_message(
                "참가자만 리매치를 신청할 수 있습니다.", ephemeral=True
            )
            return
        channel = interaction.channel
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                "텍스트 채널에서만 리매치할 수 있습니다.", ephemeral=True
            )
            return
        if channel.id in matches or channel.id in challenges:
            await interaction.response.send_message(
                "이 채널에 이미 진행 중인 키배가 있거나 대기 중인 도전장이 있습니다.",
                ephemeral=True,
            )
            return

        me = interaction.user
        other = match.teams[1][0] if me.id == match.teams[0][0].id else match.teams[0][0]
        await _send_challenge(
            interaction,
            channel,
            challenger=me,
            opponent=other,
            kind=match.kind,
            topic=match.topic,
            minutes=match.duration_minutes,
        )
        if self.rematch_button is not None:
            self.rematch_button.disabled = True
            try:
                if interaction.message is not None:
                    await interaction.message.edit(view=self)
            except discord.HTTPException:
                pass


# ---------------------------------------------------------------------------
# 키배 진행 관리
# ---------------------------------------------------------------------------

def _guild_id_of(channel: object) -> int:
    guild = getattr(channel, "guild", None)
    return int(getattr(guild, "id", 0) or 0)


def _rules_for_guild(
    guild_id: int,
    *,
    kanta: bool = False,
    jangae: bool = False,
    geunseong: bool = False,
    window_start: float = 0.0,
    window_end: float = 0.0,
) -> JudgeRules:
    settings = storage().get_settings(guild_id)
    return JudgeRules(
        banned_words=settings.banned_words,
        profanity_penalty=settings.profanity_penalty,
        allow_profanity=kanta or jangae,
        forbid_past=kanta,
        jangae=jangae,
        geunseong=geunseong,
        window_start=window_start,
        window_end=window_end,
    )


async def _judge_match(match: Match) -> tuple[Verdict, AIVerdict | None, bool]:
    """규칙 기반 판정과 (설정돼 있으면) AI 판정을 구한다.

    돌려주는 값: (규칙 판정, AI 판정 또는 None, AI 실패 여부)
    """
    entries_a = match.side_entries(0)
    entries_b = match.side_entries(1)
    guild_id = _guild_id_of(match.channel)
    settings = storage().get_settings(guild_id)
    is_kanta = match.kind == "kanta"
    is_jangae = match.kind == "jangae"
    is_geunseong = match.kind == "geunseong"
    rules = _rules_for_guild(
        guild_id,
        kanta=is_kanta,
        jangae=is_jangae,
        geunseong=is_geunseong,
        window_start=match.started_at,
        window_end=match.ends_at,
    )
    verdict = judge(entries_a, entries_b, rules=rules)
    config = _ai_config_for(settings)
    if config is None:
        return verdict, None, False

    try:
        ai = await ai_judge(
            config,
            match.topic,
            _side_ai_name(match, 0),
            entries_a,
            _side_ai_name(match, 1),
            entries_b,
            banned_words=settings.banned_words,
            kanta=is_kanta,
            jangae=is_jangae,
            geunseong=is_geunseong,
        )
    except Exception as exc:  # AIJudgeError를 포함해 어떤 실패든 규칙 기반으로 대체
        print(f"[AI] 판정에 실패해 규칙 기반으로 대체합니다: {exc}")
        return verdict, None, True
    if rules.forbid_past and (verdict.a.disqualified or verdict.b.disqualified):
        # 과거 언급으로 실격이면 AI 점수와 상관없이 실격자를 패배로 처리한다.
        if verdict.a.disqualified and verdict.b.disqualified:
            ai.winner = "tie"
        elif verdict.a.disqualified:
            ai.winner = "b"
        else:
            ai.winner = "a"
        note = disqualification_summary(verdict.a.disqualified, verdict.b.disqualified)
        if note:
            ai.summary = f"{note} {ai.summary}".strip()[:800]
    return verdict, ai, False


def _retire(match: Match) -> None:
    """키배를 끝 상태로 만들고 채널에서 치운다."""
    match.finished = True
    matches.pop(match.channel.id, None)


def _finish(match: Match) -> None:
    """수동으로 키배를 끝내고 타이머를 끈다."""
    _retire(match)
    if match.timer is not None and not match.timer.done():
        match.timer.cancel()


def _record_stats(match: Match, verdict: Verdict, ai: AIVerdict | None) -> None:
    """판정 결과를 참가자별 전적과 타입 통계에 쌓는다."""
    guild_id = _guild_id_of(match.channel)
    if not guild_id:
        return
    winner = ai.winner if ai is not None else verdict.winner
    rules = _rules_for_guild(
        guild_id,
        kanta=match.kind == "kanta",
        jangae=match.kind == "jangae",
        geunseong=match.kind == "geunseong",
    )
    results: list[PlayerResult] = []
    for side, (rule_side, ai_side) in enumerate(
        ((verdict.a, ai.a if ai is not None else None), (verdict.b, ai.b if ai is not None else None))
    ):
        if winner == "tie":
            result = "tie"
        elif (winner == "a" and side == 0) or (winner == "b" and side == 1):
            result = "win"
        else:
            result = "loss"
        team_score = ai_side.total if ai_side is not None else rule_side.total
        for player in match.teams[side]:
            report = style_report(match.entries.get(player.id, []), rules)
            results.append(
                PlayerResult(
                    user_id=player.id,
                    result=result,
                    score=team_score,
                    kanta=report.kanta,
                    jangae=report.jangae,
                    neutral=report.neutral,
                )
            )
    try:
        storage().record_results(guild_id, results)
    except Exception:
        traceback.print_exc()


async def _send_to_record_channel(match: Match, embed: discord.Embed) -> None:
    """서버에 기록 채널이 설정돼 있으면 판정 결과를 거기에도 남긴다."""
    guild_id = _guild_id_of(match.channel)
    if not guild_id:
        return
    record_channel_id = storage().get_settings(guild_id).record_channel_id
    if record_channel_id is None or record_channel_id == match.channel.id:
        return
    channel = bot.get_channel(record_channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(record_channel_id)
        except (discord.HTTPException, ValueError):
            return
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        return
    try:
        await channel.send(embed=embed)
    except discord.HTTPException:
        traceback.print_exc()


def _poll_label(match: Match, side: int) -> str:
    letter = "A" if side == 0 else "B"
    if match.team_battle:
        return f"{letter}팀"
    return match.teams[side][0].display_name[:60]


async def _update_poll_embed(interaction: discord.Interaction, poll: Poll) -> None:
    message = interaction.message
    if message is None or not message.embeds:
        return
    a_votes = sum(1 for vote in poll.votes.values() if vote == 0)
    b_votes = len(poll.votes) - a_votes
    value = (
        f"🅰️ {poll.label_a} **{a_votes}표** · "
        f"🅱️ {poll.label_b} **{b_votes}표** (총 {a_votes + b_votes}표)"
    )
    embed = message.embeds[0].copy()
    for index, existing in enumerate(embed.fields):
        if existing.name == POLL_FIELD_NAME:
            embed.set_field_at(index, name=POLL_FIELD_NAME, value=value, inline=False)
            break
    else:
        embed.add_field(name=POLL_FIELD_NAME, value=value, inline=False)
    try:
        await message.edit(embed=embed)
    except discord.HTTPException:
        traceback.print_exc()


async def _publish_verdict(
    send: Callable[..., Awaitable[object]],
    match: Match,
    verdict: Verdict,
    ai: AIVerdict | None,
    ai_failed: bool,
) -> None:
    """판정 임베드와 버튼(관전자 투표·리매치)을 보내고 전적과 기보를 남긴다."""
    embed = _verdict_embed(match, verdict, ai, ai_failed)
    poll = Poll(
        participants=frozenset(match.participant_ids),
        label_a=_poll_label(match, 0),
        label_b=_poll_label(match, 1),
    )
    view = VerdictView(poll, match)
    await send(embed=embed, view=view)
    _record_stats(match, verdict, ai)
    _record_history(match, verdict, ai)
    await _send_to_record_channel(match, embed)


def _record_history(match: Match, verdict: Verdict, ai: AIVerdict | None) -> None:
    """판결 한 줄을 `/기보`에 보여 줄 기록으로 쌓는다."""
    guild_id = _guild_id_of(match.channel)
    if not guild_id:
        return
    kind = "team" if match.team_battle else match.kind
    record = MatchRecord(
        recorded_at=time.time(),
        kind=kind,
        mode="ai" if ai is not None else "rules",
        topic=(match.topic or "").strip()[:200],
        team_a=_side_ai_name(match, 0),
        team_b=_side_ai_name(match, 1),
        winner=ai.winner if ai is not None else verdict.winner,
        score_a=ai.a.total if ai is not None else verdict.a.total,
        score_b=ai.b.total if ai is not None else verdict.b.total,
        margin=ai.margin if ai is not None else verdict.margin,
    )
    try:
        storage().record_history(guild_id, record)
    except Exception:
        traceback.print_exc()


def _followup_sender(interaction: discord.Interaction) -> Callable[..., Awaitable[object]]:
    """상호작용 응답(웹훅)으로 채널에 메시지를 보내는 함수. 보낸 메시지를 돌려받는다."""

    async def send(**kwargs: object) -> object:
        return await interaction.followup.send(wait=True, **kwargs)

    return send


_PERMISSION_LABELS: tuple[tuple[str, str], ...] = (
    ("view_channel", "채널 보기"),
    ("read_message_history", "읽기 기록 보기"),
    ("send_messages", "메시지 보내기"),
    ("embed_links", "링크 첨부"),
)


def _channel_permissions(channel: object) -> list[tuple[str, bool]]:
    """이 채널에서 봇의 권한 상태 목록. (권한 이름, 허용 여부)"""
    guild = getattr(channel, "guild", None)
    me = getattr(guild, "me", None)
    if me is None or not hasattr(channel, "permissions_for"):
        return []
    try:
        perms = channel.permissions_for(me)
    except Exception:
        return []
    checks = [(label, bool(getattr(perms, attr, False))) for attr, label in _PERMISSION_LABELS]
    if isinstance(channel, discord.Thread):
        checks.append(
            ("스레드에서 메시지 보내기", bool(getattr(perms, "send_messages_in_threads", False)))
        )
    return checks


def _missing_permissions(channel: object) -> list[str]:
    """봇이 이 채널에서 메시지를 읽고 보내는 데 빠진 권한 이름을 돌려준다."""
    missing = [label for label, ok in _channel_permissions(channel) if not ok]
    if isinstance(channel, discord.Thread) and "스레드에서 메시지 보내기" in missing and "메시지 보내기" in missing:
        missing.remove("스레드에서 메시지 보내기")
    return missing


async def _warn_missing_permissions(interaction: discord.Interaction, channel: object) -> None:
    """봇에게 채널 권한이 없으면 콘솔과 명령어 응답(본인만 보기)으로 알림는다."""
    missing = _missing_permissions(channel)
    if not missing:
        return
    print(f"[권한] 봇에게 이 채널의 권한이 없습니다: {', '.join(missing)}")
    hint = "채널 설정 > 권한에서 봇 역할에 이 권한을 주세요."
    if isinstance(channel, discord.Thread):
        hint += " 스레드에서는 봇을 스레드에 추가하거나 '스레드에서 메시지 보내기' 권한이 필요합니다."
    try:
        await interaction.followup.send(
            f"⚠️ 봇에게 이 채널의 권한이 없습니다: **{', '.join(missing)}**. "
            f"이 권한이 없으면 봇이 채팅을 읽지 못해 판정에 발언이 빠집니다. {hint}",
            ephemeral=True,
        )
    except discord.HTTPException:
        pass


async def _send_message(
    match: Match,
    content: str | None = None,
    *,
    embed: discord.Embed | None = None,
    view: discord.ui.View | None = None,
    fallback: Callable[..., Awaitable[object]] | None = None,
) -> object | None:
    """채널에 메시지를 보낸다.

    봇이 그 채널에 직접 보낼 권한이 없으면(403) 상호작용 응답(웹훅)으로 대신 보낸다.
    """
    # 값이 None인 인자는 넘기지 않는다. (웹훅 send는 view=None을 받지 않는다)
    options: dict[str, object] = {}
    if content is not None:
        options["content"] = content
    if embed is not None:
        options["embed"] = embed
    if view is not None:
        options["view"] = view
    try:
        return await match.channel.send(**options)
    except discord.Forbidden:
        if fallback is None:
            raise
        if not match.fallback_warned:
            match.fallback_warned = True
            print(
                "[권한] 봇이 채널에 직접 메시지를 보낼 수 없어 상호작용 응답으로 대신 보냅니다. "
                "봇에게 '채널 보기', '메시지 보내기', '링크 첨부' 권한을 주세요."
            )
        return await fallback(**options)


async def _conclude(
    match: Match,
    cut_text: str,
    empty_text: str,
    fallback: Callable[..., Awaitable[object]] | None = None,
) -> None:
    """키배를 끝내고 판정 결과를 보낸다. 양쪽 발언이 없으면 판정 없이 끝낸다."""
    _retire(match)
    entries_a = match.side_entries(0)
    entries_b = match.side_entries(1)
    if not entries_a and not entries_b:
        await _send_message(match, empty_text, fallback=fallback)
        return
    if cut_text:
        await _send_message(match, cut_text, fallback=fallback)
    verdict, ai, ai_failed = await _judge_match(match)

    async def publish_send(
        content: str | None = None,
        *,
        embed: discord.Embed | None = None,
        view: discord.ui.View | None = None,
    ) -> object | None:
        return await _send_message(match, content, embed=embed, view=view, fallback=fallback)

    await _publish_verdict(publish_send, match, verdict, ai, ai_failed)


async def _auto_finish(
    match: Match, fallback: Callable[..., Awaitable[object]] | None = None
) -> None:
    """키배 제한 시간이 끝나면 자동으로 판정한다."""
    try:
        delay = match.ends_at - time.time()
        if delay > 0:
            await asyncio.sleep(delay)
        await _conclude(
            match,
            "",
            "⏰ 키배 시간이 끝났습니다. 양쪽 모두 발언이 없어 판정 없이 종료합니다.",
            fallback,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        traceback.print_exc()
    finally:
        if not match.finished:
            _retire(match)


async def _disqualify_match(match: Match, culprit: Player) -> None:
    """칸타에서 과거 언급이 나오면 그 참가자를 즉시 실격 처리하고 판정한다."""
    if match.finished:
        return
    _finish(match)
    name = discord.utils.escape_markdown(culprit.display_name)
    try:
        await _send_message(
            match,
            f"🚫 **{name}**님이 과거 언급을 해서 실격되었습니다! 칸타를 즉시 종료합니다.",
            fallback=match.fallback,
        )
        await _conclude(
            match,
            "",
            "⏰ 칸타가 종료되었습니다. 기록된 발언이 없어 판정하지 않습니다.",
            match.fallback,
        )
    except Exception:
        traceback.print_exc()


async def _run_kanta(
    match: Match,
    panel: discord.Message,
    minutes: int,
    fallback: Callable[..., Awaitable[object]] | None = None,
) -> None:
    """카운트다운 뒤 칸타를 시작하고, 시간이 끝나면 컷을 외치고 자동으로 판정한다."""
    try:
        # 3-2-1 카운트다운 (처음 "3"은 안내 임베드로 이미 보여 준다)
        for number in (2, 1):
            await asyncio.sleep(1)
            await panel.edit(embed=_countdown_embed(match, number))
        await asyncio.sleep(1)

        # 실제로 시작한 순간을 기준으로 기록과 마감 시각을 다시 맞춘다.
        start_at = time.time()
        match.started_at = start_at
        match.record_from = start_at
        match.ends_at = start_at + minutes * 60
        await panel.edit(embed=_kanta_start_embed(match, minutes))

        total_seconds = minutes * 60
        for threshold, label in KANTA_NOTICES:
            if total_seconds <= threshold:
                continue
            delay = (match.ends_at - threshold) - time.time()
            if delay > 0:
                await asyncio.sleep(delay)
            await _send_message(match, f"⏳ **{label}** 남았습니다!", fallback=fallback)

        delay = match.ends_at - time.time()
        if delay > 0:
            await asyncio.sleep(delay)
        label = _KIND_LABELS.get(match.kind, "칸타")
        await _conclude(
            match,
            f"⏰ **컷!** {label}가 끝났습니다. 지금부터 판정합니다.",
            f"⏰ **컷!** {label}가 끝났습니다. 양쪽 모두 발언이 없어 판정 없이 종료합니다.",
            fallback,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        traceback.print_exc()
    finally:
        if not match.finished:
            _retire(match)


async def _begin_from_challenge(challenge: Challenge, interaction: discord.Interaction) -> None:
    """수락된 도전장으로 실제 키배·칸타를 시작한다."""
    now = time.time()
    channel = challenge.channel
    teams = ((challenge.challenger,), (challenge.opponent,))
    fallback = _followup_sender(interaction)
    await _warn_missing_permissions(interaction, channel)
    if challenge.kind in TIMED_KINDS:
        minutes = challenge.minutes
        start_at = now + COUNTDOWN_SECONDS
        match = Match(
            channel=channel,
            teams=teams,
            topic=challenge.topic,
            started_at=start_at,
            ends_at=start_at + minutes * 60,
            kind=challenge.kind,
            record_from=start_at,
            duration_minutes=minutes,
            fallback=fallback,
        )
        matches[channel.id] = match
        try:
            panel = await _send_message(
                match, embed=_countdown_embed(match, COUNTDOWN_SECONDS), fallback=fallback
            )
            match.panel = panel  # type: ignore[assignment]
            match.timer = asyncio.create_task(_run_kanta(match, panel, minutes, fallback))  # type: ignore[arg-type]
        except Exception:
            _retire(match)  # 시작 안내를 못 보냈으면 채널을 잠그지 않는다
            traceback.print_exc()
        return

    match = Match(
        channel=channel,
        teams=teams,
        topic=challenge.topic,
        started_at=now,
        ends_at=now + _match_minutes_for(_guild_id_of(channel)) * 60,
        fallback=fallback,
    )
    matches[channel.id] = match
    try:
        await _send_message(match, embed=_start_embed(match), fallback=fallback)
        match.timer = asyncio.create_task(_auto_finish(match, fallback))
    except Exception:
        _retire(match)
        traceback.print_exc()


async def _send_challenge(
    interaction: discord.Interaction,
    channel: discord.TextChannel | discord.Thread,
    *,
    challenger: Player,
    opponent: Player,
    kind: str,
    topic: str | None,
    minutes: int = 0,
) -> None:
    """도전장을 채널에 보내고 버튼을 붙인다. 슬래시 명령·리매치가 같이 쓴다."""
    challenge = Challenge(
        channel=channel,
        challenger=challenger,
        opponent=opponent,
        kind=kind,
        topic=topic,
        minutes=minutes,
        created_at=time.time(),
    )
    view = ChallengeView(challenge)
    challenges[channel.id] = challenge
    await interaction.response.send_message(embed=_challenge_embed(challenge), view=view)
    message = await interaction.original_response()
    challenge.message = message


# ---------------------------------------------------------------------------
# 슬래시 명령어
# ---------------------------------------------------------------------------

def _match_channel(
    interaction: discord.Interaction,
) -> tuple[discord.TextChannel | discord.Thread | None, str | None]:
    channel = interaction.channel
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        return None, "텍스트 채널이나 스레드에서만 키배를 열 수 있습니다."
    if channel.id in matches or channel.id in challenges:
        return None, "이 채널에는 이미 진행 중인 키배가 있거나 대기 중인 도전장이 있습니다. `/현황`으로 확인해 주세요."
    return channel, ""


def _validate_start(
    interaction: discord.Interaction, 상대: discord.Member
) -> tuple[discord.TextChannel | discord.Thread | None, str | None]:
    """도전장을 보내기 전 공통 확인. 문제가 있으면 오류 문구를 함께 돌려준다."""
    if 상대.bot:
        return None, "봇과는 키배할 수 없습니다."
    if 상대.id == interaction.user.id:
        return None, "자기 자신과는 키배할 수 없습니다."
    return _match_channel(interaction)


@bot.tree.command(name="키배", description="키배 도전장을 보냅니다. 상대가 수락하면 시작합니다.")
@app_commands.describe(상대="맞붙을 상대", 주제="키배 주제 (선택)")
@app_commands.guild_only()
async def kb_start(
    interaction: discord.Interaction,
    상대: discord.Member,
    주제: str | None = None,
) -> None:
    channel, error = _validate_start(interaction, 상대)
    if error:
        await interaction.response.send_message(error, ephemeral=True)
        return
    await _send_challenge(
        interaction,
        channel,
        challenger=interaction.user,
        opponent=상대,
        kind="keybae",
        topic=주제,
    )


@bot.tree.command(name="칸타", description="칸타 도전장을 보냅니다. 상대가 수락하면 카운트다운 뒤 시작합니다.")
@app_commands.describe(
    상대="맞붙을 상대",
    주제="키배 주제 (선택)",
    시간="진행 시간(분). 1~10분, 비우면 서버 설정(기본 3분)",
)
@app_commands.guild_only()
async def kanta_start(
    interaction: discord.Interaction,
    상대: discord.Member,
    주제: str | None = None,
    시간: int | None = None,
) -> None:
    channel, error = _validate_start(interaction, 상대)
    if error:
        await interaction.response.send_message(error, ephemeral=True)
        return
    if 시간 is not None and not 1 <= 시간 <= KANTA_MAX_MINUTES:
        await interaction.response.send_message(
            f"시간은 1분에서 {KANTA_MAX_MINUTES}분 사이로 정해 주세요.", ephemeral=True
        )
        return
    minutes = 시간 if 시간 is not None else storage().get_settings(interaction.guild_id or 0).kanta_minutes
    await _send_challenge(
        interaction,
        channel,
        challenger=interaction.user,
        opponent=상대,
        kind="kanta",
        topic=주제,
        minutes=minutes,
    )


@bot.tree.command(name="장애타", description="장애타 도전장을 보냅니다. 상대가 수락하면 카운트다운 뒤 시작합니다.")
@app_commands.describe(
    상대="맞붙을 상대",
    주제="키배 주제 (선택)",
    시간="진행 시간(분). 1~10분, 비우면 서버 설정(기본 3분)",
)
@app_commands.guild_only()
async def jangae_start(
    interaction: discord.Interaction,
    상대: discord.Member,
    주제: str | None = None,
    시간: int | None = None,
) -> None:
    channel, error = _validate_start(interaction, 상대)
    if error:
        await interaction.response.send_message(error, ephemeral=True)
        return
    if 시간 is not None and not 1 <= 시간 <= KANTA_MAX_MINUTES:
        await interaction.response.send_message(
            f"시간은 1분에서 {KANTA_MAX_MINUTES}분 사이로 정해 주세요.", ephemeral=True
        )
        return
    minutes = 시간 if 시간 is not None else storage().get_settings(interaction.guild_id or 0).jangae_minutes
    await _send_challenge(
        interaction,
        channel,
        challenger=interaction.user,
        opponent=상대,
        kind="jangae",
        topic=주제,
        minutes=minutes,
    )


@bot.tree.command(name="근성타", description="근성타 도전장을 보냅니다. 상대가 수락하면 카운트다운 뒤 시작합니다.")
@app_commands.describe(
    상대="맞붙을 상대",
    주제="키배 주제 (선택)",
    시간="진행 시간(분). 1~10분, 비우면 서버 설정(기본 3분)",
)
@app_commands.guild_only()
async def geunseong_start(
    interaction: discord.Interaction,
    상대: discord.Member,
    주제: str | None = None,
    시간: int | None = None,
) -> None:
    channel, error = _validate_start(interaction, 상대)
    if error:
        await interaction.response.send_message(error, ephemeral=True)
        return
    if 시간 is not None and not 1 <= 시간 <= KANTA_MAX_MINUTES:
        await interaction.response.send_message(
            f"시간은 1분에서 {KANTA_MAX_MINUTES}분 사이로 정해 주세요.", ephemeral=True
        )
        return
    minutes = 시간 if 시간 is not None else storage().get_settings(interaction.guild_id or 0).geunseong_minutes
    await _send_challenge(
        interaction,
        channel,
        challenger=interaction.user,
        opponent=상대,
        kind="geunseong",
        topic=주제,
        minutes=minutes,
    )


@bot.tree.command(name="팀전", description="팀을 나눠 키배를 바로 시작합니다. (최대 3:3)")
@app_commands.describe(
    상대1="B팀(상대팀) 첫 번째 멤버",
    상대2="B팀 두 번째 멤버 (선택)",
    상대3="B팀 세 번째 멤버 (선택)",
    팀원1="A팀(내 팀) 두 번째 멤버 (선택)",
    팀원2="A팀 세 번째 멤버 (선택)",
    주제="키배 주제 (선택)",
)
@app_commands.guild_only()
async def team_start(
    interaction: discord.Interaction,
    상대1: discord.Member,
    상대2: discord.Member | None = None,
    상대3: discord.Member | None = None,
    팀원1: discord.Member | None = None,
    팀원2: discord.Member | None = None,
    주제: str | None = None,
) -> None:
    channel, error = _match_channel(interaction)
    if error:
        await interaction.response.send_message(error, ephemeral=True)
        return

    team_a: list[Player] = [interaction.user]
    team_b: list[Player] = [상대1]
    for extra in (팀원1, 팀원2):
        if extra is not None:
            team_a.append(extra)
    for extra in (상대2, 상대3):
        if extra is not None:
            team_b.append(extra)

    everyone: list[Player] = team_a + team_b
    if any(player.bot for player in everyone):
        await interaction.response.send_message("봇은 팀전에 넣을 수 없습니다.", ephemeral=True)
        return
    if len({player.id for player in everyone}) != len(everyone):
        await interaction.response.send_message("같은 사람을 두 번 넣을 수 없습니다.", ephemeral=True)
        return

    now = time.time()
    match = Match(
        channel=channel,
        teams=(tuple(team_a), tuple(team_b)),
        topic=주제,
        started_at=now,
        ends_at=now + _match_minutes_for(interaction.guild_id or 0) * 60,
        team_battle=True,
        fallback=_followup_sender(interaction),
    )
    matches[channel.id] = match
    try:
        await interaction.response.send_message(embed=_start_embed(match))
    except Exception:
        _retire(match)  # 시작 안내를 못 보냈으면 채널을 잠그지 않는다
        raise
    await _warn_missing_permissions(interaction, channel)
    match.timer = asyncio.create_task(_auto_finish(match, _followup_sender(interaction)))


@bot.tree.command(name="판결", description="진행 중인 키배를 끝내고 승자를 가립니다.")
@app_commands.guild_only()
async def kb_judge(interaction: discord.Interaction) -> None:
    match = matches.get(interaction.channel_id or 0)
    if match is None:
        await interaction.response.send_message("이 채널에는 진행 중인 키배가 없습니다.", ephemeral=True)
        return
    if match.kind in TIMED_KINDS:
        label = _KIND_LABELS[match.kind]
        await interaction.response.send_message(
            f"{label}는 정해진 시간이 끝나면 자동으로 판정합니다. 중단하려면 참가자가 `/키배취소`를 입력하세요.",
            ephemeral=True,
        )
        return

    entries_a = match.side_entries(0)
    entries_b = match.side_entries(1)
    _finish(match)

    if not entries_a and not entries_b:
        await interaction.response.send_message("양쪽 모두 발언이 없어 판정 없이 키배를 종료했습니다.")
        return

    # AI 호출은 몇 초 걸릴 수 있으므로 먼저 "생각 중" 응답을 보낸다.
    await interaction.response.defer()
    verdict, ai, ai_failed = await _judge_match(match)
    await _publish_verdict(interaction.followup.send, match, verdict, ai, ai_failed)


@bot.tree.command(name="키배취소", description="진행 중인 키배·칸타·근성타·도전장을 취소합니다.")
@app_commands.guild_only()
async def kb_cancel(interaction: discord.Interaction) -> None:
    cid = interaction.channel_id or 0
    match = matches.get(cid)
    if match is not None:
        if interaction.user.id not in match.participant_ids:
            await interaction.response.send_message("키배 참가자만 취소할 수 있습니다.", ephemeral=True)
            return
        _finish(match)
        if match.kind in TIMED_KINDS:
            text = f"🛑 {_KIND_LABELS[match.kind]}가 취소되었습니다."
        else:
            text = "🛑 키배가 취소되었습니다."
        await interaction.response.send_message(text)
        if match.kind in TIMED_KINDS and match.panel is not None:
            try:
                await match.panel.edit(embed=_kanta_cancelled_embed(match))
            except discord.HTTPException:
                pass
        return

    challenge = challenges.get(cid)
    if challenge is not None:
        if interaction.user.id not in (challenge.challenger.id, challenge.opponent.id):
            await interaction.response.send_message("도전자나 상대만 취소할 수 있습니다.", ephemeral=True)
            return
        challenge.resolved = True
        challenges.pop(cid, None)
        await interaction.response.send_message("🛑 도전장을 취소했습니다.")
        if challenge.message is not None:
            try:
                await challenge.message.edit(embed=_cancelled_challenge_embed(), view=None)
            except discord.HTTPException:
                pass
        return

    await interaction.response.send_message("이 채널에는 진행 중인 키배가 없습니다.", ephemeral=True)


@bot.tree.command(name="현황", description="이 채널의 진행 중인 키배·도전장 상태를 보여 줍니다.")
@app_commands.guild_only()
async def kb_status(interaction: discord.Interaction) -> None:
    cid = interaction.channel_id or 0
    match = matches.get(cid)
    if match is not None:
        await interaction.response.send_message(embed=_status_embed(match))
        return
    challenge = challenges.get(cid)
    if challenge is not None:
        await interaction.response.send_message(embed=_challenge_status_embed(challenge))
        return
    await interaction.response.send_message("이 채널에는 진행 중인 키배나 도전장이 없습니다.", ephemeral=True)


@bot.tree.command(name="전적", description="유저의 전적과 타입 누적 통계를 보여 줍니다.")
@app_commands.describe(유저="전적을 볼 유저 (선택, 기본은 나)")
@app_commands.guild_only()
async def kb_record(interaction: discord.Interaction, 유저: discord.Member | None = None) -> None:
    target = 유저 or interaction.user
    stats = storage().get_user_stats(interaction.guild_id or 0, target.id)
    name = discord.utils.escape_markdown(target.display_name)
    if stats is None:
        await interaction.response.send_message(f"**{name}**님은 아직 전적이 없습니다.", ephemeral=True)
        return

    embed = discord.Embed(title=f"📊 {name}의 전적", color=discord.Color.blurple())
    embed.description = (
        f"🏆 {stats.wins}승 · 💀 {stats.losses}패 · 🤝 {stats.ties}무  (총 {stats.rounds}판)\n"
        f"승률 **{stats.win_rate:.1f}%** · 평균 점수 **{stats.avg_score:.1f}점**"
    )
    typed = stats.kanta + stats.jangae
    kanta_percent = round(stats.kanta / typed * 100) if typed else 0
    jangae_percent = 100 - kanta_percent if typed else 0
    embed.add_field(
        name="발언 타입 누적",
        value=(
            f"🧠 칸타(논리타) {stats.kanta}타 ({kanta_percent}%)\n"
            f"💢 장애타 {stats.jangae}타 ({jangae_percent}%)\n"
            f"➖ 중립 {stats.neutral}타"
        ),
        inline=False,
    )
    embed.set_footer(text="팀전은 팀 점수를 각자에게 기록합니다. 타입은 규칙 기반 판독 결과를 쌓습니다.")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="랭킹", description="서버의 키배 랭킹 TOP 10을 보여 줍니다.")
@app_commands.guild_only()
async def kb_ranking(interaction: discord.Interaction) -> None:
    guild = interaction.guild
    rows = storage().top_stats(interaction.guild_id or 0, 10)
    if not rows:
        await interaction.response.send_message(
            "아직 랭킹 기록이 없습니다. 키배를 한 판 끝내면 쌓입니다.", ephemeral=True
        )
        return

    medals = ("🥇", "🥈", "🥉")
    lines: list[str] = []
    for rank, (user_id, st) in enumerate(rows, 1):
        member = guild.get_member(user_id) if guild is not None else None
        name = discord.utils.escape_markdown(member.display_name if member is not None else str(user_id))
        mark = medals[rank - 1] if rank <= 3 else f"**{rank}.**"
        lines.append(
            f"{mark} {name} — {st.wins}승 {st.losses}패 {st.ties}무 · "
            f"승률 {st.win_rate:.0f}% · 평균 {st.avg_score:.1f}점"
        )
    embed = discord.Embed(title="🏆 키배 랭킹 TOP 10", description="\n".join(lines), color=discord.Color.gold())
    embed.set_footer(text="승리 수 → 패배 적은 순 → 누적 점수 순")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="기보", description="서버의 최근 판결 기록을 보여 줍니다.")
@app_commands.guild_only()
async def kb_history(interaction: discord.Interaction) -> None:
    rows = storage().recent_history(interaction.guild_id or 0, HISTORY_LIMIT)
    if not rows:
        await interaction.response.send_message(
            "아직 판결 기록이 없습니다. 키배를 한 판 끝내면 쌓입니다.", ephemeral=True
        )
        return

    lines: list[str] = []
    for record in rows:
        kind = _KIND_LABELS.get(record.kind, record.kind)
        mode = "🤖 AI" if record.mode == "ai" else "⚙️ 규칙"
        if record.winner == "tie":
            head = "🤝 무승부"
        elif record.winner == "a":
            head = f"🏆 {_shorten(record.team_a, 40)} 승"
        else:
            head = f"🏆 {_shorten(record.team_b, 40)} 승"
        topic = _shorten(record.topic, 60) if record.topic else "자유 주제"
        lines.append(
            f"<t:{int(record.recorded_at)}:d> · {kind} · {mode} — **{head}**\n"
            f"점수 {record.score_a:.1f} : {record.score_b:.1f} · 주제: {topic}"
        )
    embed = discord.Embed(
        title="📜 최근 판결 기록",
        description="\n\n".join(lines),
        color=discord.Color.gold(),
    )
    embed.set_footer(text=f"최근 {HISTORY_LIMIT}판까지 보여 줍니다. 판결이 끝날 때마다 쌓입니다.")
    await interaction.response.send_message(embed=embed)


HELP_SECTIONS: tuple[tuple[str, str], ...] = (
    (
        "⚔️ 키배",
        "`/키배 상대 [주제]` — 도전장을 보냅니다. 상대가 수락하면 시작하고, `주제`는 비워도 됩니다.",
    ),
    (
        "🔢 칸타",
        "`/칸타 상대 [주제] [시간]` — 수락하면 3-2-1 카운트다운 뒤 시작하고, 시간(1~10분)이 끝나면 자동으로 판정합니다. "
        "칸타에서는 욕설이 허용이고, 과거 언급은 즉시 실격입니다.",
    ),
    (
        "💢 장애타",
        "`/장애타 상대 [주제] [시간]` — 수락하면 3-2-1 카운트다운 뒤 시작하고, 시간(1~10분)이 끝나면 자동으로 판정합니다. "
        "욕설은 허용이고, 욕설을 얼마나 잘하는지(욕설력·화력·독창성·성실도)로 판정합니다.",
    ),
    (
        "💪 근성타",
        "`/근성타 상대 [주제] [시간]` — 수락하면 3-2-1 카운트다운 뒤 시작하고, 시간(1~10분)이 끝나면 자동으로 판정합니다. "
        "정해진 시간 동안 말을 끊지 않고 마지막까지 버티는 쪽이 이깁니다(지속력·물량·꾸준함·성실도).",
    ),
    (
        "👥 팀전",
        "`/팀전 상대1 [상대2] [상대3] [팀원1] [팀원2] [주제]` — 팀을 나눠 바로 시작합니다. (최대 3:3)",
    ),
    (
        "⚖️ 판결 · 취소 · 현황",
        "`/판결` — 키배를 끝내고 판정합니다.\n"
        "`/키배취소` — 참가자가 진행 중인 키배·칸타·장애타·근성타·도전장을 취소합니다.\n"
        "`/현황` — 남은 시간, 발언 수, 현재 점수를 보여 줍니다.",
    ),
    (
        "📊 기록",
        "`/전적 [유저]` — 승패·승률·발언 타입 통계\n"
        "`/랭킹` — 서버 랭킹 TOP 10\n"
        "`/기보` — 최근 판결 기록 5판\n"
        "`/진단` — 봇이 이 채널을 읽고 보낼 수 있는지 확인",
    ),
    (
        "⚙️ 설정 (관리자)",
        "`/설정` — 기록 채널, 칸타·장애타·근성타 시간, 키배 제한 시간, 금지어, 욕설 감점, AI 키·모델을 바꿉니다. "
        "AI 키는 Gemini(`AIza...`), OpenRouter(`sk-or-...`), NVIDIA(`nvapi-...`)를 지원합니다.",
    ),
)


@bot.tree.command(name="도움말", description="봇의 명령어와 사용법을 보여 줍니다.")
async def kb_help(interaction: discord.Interaction) -> None:
    embed = discord.Embed(
        title="📖 키배 심판 봇 도움말",
        description=(
            "말싸움(키배)을 기록하고 점수를 매겨 승자를 가려 줍니다. "
            "진행 중인 키배는 채널마다 하나만 열 수 있습니다."
        ),
        color=discord.Color.blurple(),
    )
    for name, value in HELP_SECTIONS:
        embed.add_field(name=name, value=value, inline=False)
    embed.set_footer(text="점수는 재미로만 보세요. 자세한 기준은 서버 안내를 참고하세요.")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="진단", description="봇이 이 채널을 읽고 보낼 수 있는지 확인합니다.")
@app_commands.guild_only()
async def kb_diag(interaction: discord.Interaction) -> None:
    channel = interaction.channel
    checks = _channel_permissions(channel)
    if checks:
        perm_text = "\n".join(f"{'✅' if ok else '❌'} {label}" for label, ok in checks)
    else:
        perm_text = "확인할 수 없음"

    cid = interaction.channel_id or 0
    last = _channel_message_at.get(cid)
    if last is None:
        read_text = (
            "❌ 이 채널에서 받은 채팅이 아직 없습니다. "
            "봇이 채팅을 못 읽고 있으면 채널 보기·읽기 기록 보기 권한을 확인해 주세요. "
            "채팅을 보낸 뒤 다시 `/진단`을 입력해 보세요."
        )
    else:
        read_text = f"✅ 마지막으로 받은 채팅: <t:{int(last)}:R>"

    match = matches.get(cid)
    if match is None:
        match_text = "이 채널에 진행 중인 키배 없음"
    else:
        kind = _KIND_LABELS.get(
            "team" if match.team_battle else match.kind, match.kind
        )
        people = []
        for team in match.teams:
            for player in team:
                count = len(match.entries.get(player.id, []))
                people.append(f"{_shorten(player.display_name, 20)} {count}개")
        match_text = f"{kind} 진행 중 · 기록된 발언: " + " · ".join(people)

    embed = discord.Embed(title="🩺 봇 진단", color=discord.Color.blurple())
    embed.add_field(name="이 채널 권한", value=perm_text, inline=False)
    embed.add_field(name="채팅 수신", value=read_text, inline=False)
    embed.add_field(name="현재 키배", value=match_text, inline=False)
    embed.set_footer(text="권한이 막혀 있으면 채널 편집 > 권한에서 봇 역할을 허용해 주세요.")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="설정", description="서버 설정을 보거나 바꿉니다. (관리자 전용)")
@app_commands.describe(
    기록채널="판정 결과를 따로 남길 채널",
    기록끄기="기록 채널 저장을 끕니다",
    칸타시간="칸타 기본 시간(분), 1~10",
    장애타시간="장애타 기본 시간(분), 1~10",
    근성타시간="근성타 기본 시간(분), 1~10",
    매치시간="키배 제한 시간(분), 1~120. 0이면 기본값",
    금지어="쉼표로 구분한 금지어 목록. '없음'이면 비웁니다",
    욕설감점="욕설·금지어 1회당 태도 감점 (0~5, 기본 3)",
    AI키="AI 심판에 쓸 API 키. Gemini(AIza...), OpenRouter(sk-or-...), NVIDIA(nvapi-...) 키. '없음'이면 지웁니다",
    AI모델="AI 모델 이름 (선택). '없음'이면 기본 모델로 되돌립니다",
)
@app_commands.rename(AI키="ai키", AI모델="ai모델")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def kb_settings(
    interaction: discord.Interaction,
    기록채널: discord.TextChannel | None = None,
    기록끄기: bool = False,
    칸타시간: int | None = None,
    장애타시간: int | None = None,
    근성타시간: int | None = None,
    매치시간: int | None = None,
    금지어: str | None = None,
    욕설감점: float | None = None,
    AI키: str | None = None,
    AI모델: str | None = None,
) -> None:
    permissions = getattr(interaction.user, "guild_permissions", None)
    if permissions is None or not permissions.manage_guild:
        await interaction.response.send_message("서버 관리자만 설정을 볼 수 있습니다.", ephemeral=True)
        return

    guild_id = interaction.guild_id or 0
    settings = storage().get_settings(guild_id)
    changed: list[str] = []

    if 기록채널 is not None:
        settings.record_channel_id = 기록채널.id
        changed.append(f"기록 채널 → {기록채널.mention}")
    if 기록끄기:
        settings.record_channel_id = None
        changed.append("기록 채널 저장 끄기")
    if 칸타시간 is not None:
        if not 1 <= 칸타시간 <= KANTA_MAX_MINUTES:
            await interaction.response.send_message(
                f"칸타 시간은 1분에서 {KANTA_MAX_MINUTES}분 사이로 정해 주세요.", ephemeral=True
            )
            return
        settings.kanta_minutes = 칸타시간
        changed.append(f"칸타 기본 시간 → {칸타시간}분")
    if 장애타시간 is not None:
        if not 1 <= 장애타시간 <= KANTA_MAX_MINUTES:
            await interaction.response.send_message(
                f"장애타 시간은 1분에서 {KANTA_MAX_MINUTES}분 사이로 정해 주세요.", ephemeral=True
            )
            return
        settings.jangae_minutes = 장애타시간
        changed.append(f"장애타 기본 시간 → {장애타시간}분")
    if 근성타시간 is not None:
        if not 1 <= 근성타시간 <= KANTA_MAX_MINUTES:
            await interaction.response.send_message(
                f"근성타 시간은 1분에서 {KANTA_MAX_MINUTES}분 사이로 정해 주세요.", ephemeral=True
            )
            return
        settings.geunseong_minutes = 근성타시간
        changed.append(f"근성타 기본 시간 → {근성타시간}분")
    if 매치시간 is not None:
        if not 0 <= 매치시간 <= MATCH_MAX_MINUTES:
            await interaction.response.send_message(
                f"키배 제한 시간은 1분에서 {MATCH_MAX_MINUTES}분 사이로 정해 주세요. (0이면 기본값)",
                ephemeral=True,
            )
            return
        if 매치시간 == 0:
            settings.match_minutes = 0
            changed.append(f"키배 제한 시간 → 기본값 ({MATCH_MINUTES}분)")
        else:
            settings.match_minutes = 매치시간
            changed.append(f"키배 제한 시간 → {매치시간}분")
    if 금지어 is not None:
        text = 금지어.strip()
        if text in ("", "없음"):
            settings.banned_words = ()
            changed.append("금지어 비움")
        else:
            words: list[str] = []
            for raw in re.split(r"[,，\n]", text):
                word = raw.strip()
                if word and word not in words:
                    words.append(word)
            if not words:
                await interaction.response.send_message("금지어를 하나 이상 넣어 주세요. (또는 '없음')", ephemeral=True)
                return
            if len(words) > 30 or any(len(word) > 20 for word in words):
                await interaction.response.send_message(
                    "금지어는 최대 30개, 단어당 20자까지 넣을 수 있습니다.", ephemeral=True
                )
                return
            settings.banned_words = tuple(words)
            changed.append(f"금지어 → {', '.join(words)}")
    if 욕설감점 is not None:
        if not 0 <= 욕설감점 <= 5:
            await interaction.response.send_message("욕설 감점은 0에서 5 사이로 정해 주세요.", ephemeral=True)
            return
        settings.profanity_penalty = float(욕설감점)
        changed.append(f"욕설·금지어 감점 → 1회당 {욕설감점:g}점")
    if AI키 is not None:
        key_text = AI키.strip()
        if key_text == "없음":
            settings.ai_api_key = ""
            settings.ai_provider = ""
            changed.append("AI 키 → 지움")
        elif not key_text:
            await interaction.response.send_message(
                "AI 키가 비어 있습니다. 지우려면 '없음'을 넣어 주세요.", ephemeral=True
            )
            return
        elif _detect_provider(key_text) is None:
            await interaction.response.send_message(
                "AI 키 형식을 알 수 없습니다. Gemini는 AIza, OpenRouter는 sk-or-, NVIDIA는 nvapi-로 시작합니다.",
                ephemeral=True,
            )
            return
        elif len(key_text) > 300:
            await interaction.response.send_message("AI 키가 너무 깁니다.", ephemeral=True)
            return
        else:
            settings.ai_api_key = key_text
            settings.ai_provider = _detect_provider(key_text) or ""
            changed.append(f"AI 키 → 설정됨 ({settings.ai_provider})")  # 키 값은 응답에 쓰지 않는다
    if AI모델 is not None:
        model_text = AI모델.strip()
        if model_text == "없음":
            settings.ai_model = ""
            changed.append("AI 모델 → 기본값")
        elif not model_text or len(model_text) > 100 or any(ch.isspace() for ch in model_text):
            await interaction.response.send_message(
                "AI 모델 이름은 공백 없이 100자 이하로 넣어 주세요. (또는 '없음')", ephemeral=True
            )
            return
        else:
            settings.ai_model = model_text
            changed.append(f"AI 모델 → {model_text}")

    if changed:
        storage().save_settings(guild_id, settings)
        await interaction.response.send_message(
            content="⚙️ 설정을 바꿨습니다.\n- " + "\n- ".join(changed),
            embed=_settings_embed(settings),
            ephemeral=AI키 is not None,  # 키를 넣은 응답은 본인에게만 보인다
        )
    else:
        await interaction.response.send_message(embed=_settings_embed(settings), ephemeral=True)


# ---------------------------------------------------------------------------
# 이벤트
# ---------------------------------------------------------------------------

@bot.event
async def on_ready() -> None:
    print(f"로그인 완료: {bot.user} (서버 {len(bot.guilds)}개)")


@bot.event
async def on_message(message: discord.Message) -> None:
    if message.author.bot or message.guild is None:
        return
    now = time.time()
    _channel_message_at[message.channel.id] = now
    match = matches.get(message.channel.id)
    if match is None or match.finished or now < match.record_from or now > match.ends_at:
        return

    participant_ids = match.participant_ids
    if message.author.id not in participant_ids:
        return

    content = message.content.strip()
    if not content and not message.attachments:
        return

    replied_to_opponent = False
    ref = message.reference
    if ref is not None:
        target = ref.resolved
        if target is None and ref.message_id is not None:
            try:
                target = await message.channel.fetch_message(ref.message_id)
            except discord.HTTPException:
                target = None
        target_author = getattr(target, "author", None)
        if (
            target_author is not None
            and target_author.id in participant_ids
            and target_author.id != message.author.id
        ):
            replied_to_opponent = True

    match.entries[message.author.id].append(
        Entry(
            content=content,
            attachments=len(message.attachments),
            replied_to_opponent=replied_to_opponent,
            at=now,
        )
    )
    if match.kind == "kanta" and past_hits(content) > 0:
        await _disqualify_match(match, message.author)


def main() -> None:
    # 기본은 BOT_TOKEN이고, 예전 이름인 DISCORD_BOT_TOKEN도 대체로 읽는다.
    token = os.getenv("BOT_TOKEN", "").strip() or os.getenv("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "BOT_TOKEN이 없습니다. .env 파일이나 환경 변수에 봇 토큰을 넣어 주세요."
        )
    bot.run(token)


if __name__ == "__main__":
    main()
