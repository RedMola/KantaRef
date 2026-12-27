"""키배 심판 디스코드 봇.

슬래시 명령어:
    /키배 상대 [주제]          - 키배 도전장 (상대가 수락하면 시작)
    /칸타 상대 [주제] [시간]    - 칸타 도전장 (수락하면 카운트다운 뒤 시작, 끝나면 자동 판정)
    /장애타 상대 [주제] [시간]  - 장애타 도전장 (욕설 실력으로 자동 판정)
    /근성타 상대 [주제] [시간]  - 근성타 도전장 (마지막까지 버티기로 자동 판정)
    /팀전 상대1 [상대2] [상대3] [팀원1] [팀원2] [주제] - 팀전 키배 바로 시작 (최대 3:3)
    /판결                      - 키배를 끝내고 판정
    /속도전 상대 [주제]         - 60초·1인 1발언 속도전 도전장
    /키배취소                  - 키배·칸타·도전장 취소
    /기권                      - 진행 중인 경기에서 기권 (상대 승리)
    /현황                      - 진행 중인 키배·도전장 상태
    /전적 [유저]               - 전적·연승·업적·타입 누적 통계
    /랭킹 [이번달]             - 서버 랭킹 TOP 10 (전체 또는 이번 달)
    /시즌초기화                - 이번 달 시즌 전적 지우기 (관리자)
    /기보 [번호]               - 최근 판결 기록 또는 한 판 상세 보기
    /주제                      - 랜덤 주제 하나
    /포인트 [유저]             - 가상 포인트 잔액
    /베팅 선택 금액             - 진행 중인 경기 승자에 포인트 걸기
    /토너먼트 [시간]            - 참가 신청을 받아 토너먼트 개최
    /예약 상대 시간 [주제]      - 예약 도전장 (KST HH:MM)
    /예약목록 /예약취소 번호     - 예약 확인·취소
    /키배강제종료 [사유] [유저]  - 경기·도전장 강제 종료 (관리자)
    /도움말                    - 명령어와 사용법
    /설정 ...                  - 서버 설정 (관리자 전용)
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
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
from storage import (
    DEFAULT_POINTS,
    GuildSettings,
    MatchRecord,
    PlayerResult,
    Reservation,
    Storage,
    UserStats,
    current_season,
)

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
_KIND_LABELS = {
    "keybae": "키배",
    "kanta": "칸타",
    "jangae": "장애타",
    "geunseong": "근성타",
    "speed": "속도전",
    "team": "팀전",
}
# 타이머 모드 이름: 종류 -> 표시 문구
_TIMED_TITLES = {
    "kanta": "🔢 칸타",
    "jangae": "💢 장애타",
    "geunseong": "💪 근성타",
    "speed": "⚡ 속도전",
}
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
TIMED_KINDS = ("kanta", "jangae", "geunseong", "speed")  # 카운트다운·제한 시간·자동 판정 모드
SPEED_SECONDS = 60  # 속도전 진행 시간
SPEED_CHAR_LIMIT = 300  # 속도전 발언당 글자 제한
TONE_CHOICES = ("진지", "해설가", "냉정")  # AI 심판 말투 (/설정 ai말투)
KST = timezone(timedelta(hours=9))
MAX_TOURNAMENT_PLAYERS = 8
RANDOM_TOPIC_ALIASES = ("랜덤", "아무거나", "랜덤 주제", "랜덤주제", "random")
TOPICS: tuple[str, ...] = (
    "민초는 음식인가",
    "탕수육 부먹 vs 찍먹",
    "계란은 먼저 vs 라면 먼저",
    "여름 vs 겨울",
    "고양이 vs 강아지",
    "아침형 인간 vs 저녁형 인간",
    "부산 vs 서울",
    "아이폰 vs 갤럭시",
    "PC vs 콘솔",
    "프로게이머 vs 일반인",
    "대학 간판 vs 전공 적성",
    "군대는 필요한가",
    "SNS는 삶을 풍요롭게 하는가",
    "숙제는 폐지해야 하는가",
    "AI는 일자리를 빼앗는가",
    "전기차 vs 내연기관",
    "편의점 음식 vs 배달 음식",
    "독서 vs 영상",
    "혼밥은 괜찮은가",
    "무한리필은 이득인가",
    "운동은 아침에 vs 저녁에",
    "코딩은 문과도 할 수 있는가",
    "로또 1등 당첨금을 다 써도 되는가",
    "반려동물은 가족인가",
    "온라인 수업 vs 대면 수업",
    "치킨 vs 피자",
    "민트초코는 맛있는가",
    "과제는 혼자 vs 같이",
    "잠은 6시간 vs 8시간",
    "카페인은 약인가 독인가",
    "유튜버는 직업인가",
    "게임은 예술인가",
    "교복은 필요한가",
    "지하철 vs 버스",
    "여행은 계획형 vs 즉흥형",
    "책은 종이책 vs 전자책",
    "회식은 필요한가",
    "신작 게임은 정가로 사야 하는가",
    "고백은 직접 vs 문자",
    "산책은 산 vs 바다",
)
# 타이머 모드 중 남은 시간 안내: (남은 초, 표시 문구)
KANTA_NOTICES: tuple[tuple[int, str], ...] = ((60, "1분"), (30, "30초"), (10, "10초"))
CHALLENGE_TIMEOUT = 300  # 도전장 응답 대기 시간(초)
POLL_FIELD_NAME = "🗳️ 관전자 투표"

@dataclass
class StoredPlayer:
    """봇 재시작 뒤 DB에서 복구한 참가자 정보."""

    id: int
    display_name: str
    bot: bool = False

    @property
    def mention(self) -> str:
        return f"<@{self.id}>"


Player = discord.Member | discord.User | StoredPlayer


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
    round_label: str = ""  # 토너먼트 경기 이름 (판정 제목에 쓴다)
    tournament: "Tournament | None" = None  # 토너먼트 경기면 토너먼트 객체
    votes: dict[int, int] = field(default_factory=dict)  # 관전자 예측 투표: user_id -> 0/1
    prediction_message_id: int | None = None  # 관전자 예측 투표 메시지 id
    bets: dict[int, tuple[int, int]] = field(default_factory=dict)  # user_id -> (side, 금액)
    bet_names: dict[int, str] = field(default_factory=dict)  # user_id -> 표시 이름
    result_future: asyncio.Future[str | None] | None = None  # 토너먼트 결과 대기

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


@dataclass
class Tournament:
    """토너먼트 진행 상태 (메모리에만 둔다. 봇을 재시작하면 끝난다)."""

    channel: discord.TextChannel | discord.Thread
    host: Player
    minutes: int
    players: list[Player] = field(default_factory=list)
    message: discord.Message | None = None
    started: bool = False
    cancelled: bool = False
    champion: Player | None = None


# 채널 id -> 진행 중인 키배 / 대기 중인 도전장.
# 버튼 뷰는 discord.py가 메시지 id별로 붙잡아 두므로 따로 보관하지 않는다.
matches: dict[int, Match] = {}
challenges: dict[int, Challenge] = {}
tournaments: dict[int, Tournament] = {}
# 예약 id -> 예약 도전장을 보내는 타이머 작업
_reservation_tasks: dict[int, asyncio.Task[None]] = {}
# 채널 id -> 봇이 마지막으로 받은 채팅 시각 (/진단에서 쓴다)
_channel_message_at: dict[int, float] = {}
_state_restored = False  # 재시작 복구를 한 번만 한다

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


def _pick_topic() -> str:
    """랜덤 주제를 하나 고른다."""
    return random.choice(TOPICS)


def _resolve_topic(topic: str | None) -> str | None:
    """주제에 '랜덤'을 넣으면 무작위 주제로 바꾼다."""
    if topic is not None and topic.strip().lower() in RANDOM_TOPIC_ALIASES:
        return _pick_topic()
    return topic


def _notify_mention(guild_id: int) -> str | None:
    """경기 시작 때 멘션할 알림 역할. 없으면 None."""
    if not guild_id:
        return None
    role_id = storage().get_settings(guild_id).notify_role_id
    return f"<@&{role_id}>" if role_id else None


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
    elif challenge.kind == "speed":
        title = "⚡ 속도전 도전장!"
        mode = f"속도전 · {SPEED_SECONDS}초 · 1인 1발언({SPEED_CHAR_LIMIT}자 제한)"
        rule = (
            f"{challenge.opponent.mention}이(가) **수락**을 누르면 3-2-1 카운트다운 뒤 시작합니다. "
            f"{SPEED_SECONDS}초 동안 한 사람당 발언 1개만(최대 {SPEED_CHAR_LIMIT}자) 기록하고, 시간이 끝나면 자동으로 판정합니다.\n"
            "**속도전 규칙:** 욕설·금지어는 태도에서 감점 · 기본 키배 기준으로 판정"
        )
        color = discord.Color.dark_teal()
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
    elif challenge.kind == "speed":
        mode = f"속도전 · {SPEED_SECONDS}초 · 1인 1발언"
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
    elif match.kind == "speed":
        title = "⚡ 속도전 시작!"
        body = (
            f"지금부터 **{SPEED_SECONDS}초** 동안 한 사람당 발언 **1개만** 기록합니다. (한 발언은 {SPEED_CHAR_LIMIT}자까지)\n"
            "시간이 끝나면 봇이 **컷!**을 외치고 바로 판정합니다.\n"
            "끝나기 전에는 `/판결`로 판정할 수 없습니다.\n\n"
            "**속도전 규칙:** 욕설·금지어는 태도에서 감점 · 기본 키배 기준으로 판정"
        )
        footer_rule = "60초 · 1발언 · 300자"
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
    extra_note: str = "",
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
    if extra_note:
        description += f"\n{extra_note}"

    kind_label = _KIND_LABELS.get(match.kind, "키배")
    if match.round_label:
        kind_label = match.round_label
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
    embed.add_field(
        name="관전자 예측 점수",
        value=f"표 차이 1표당 {settings.vote_bonus}점" if settings.vote_bonus > 0 else "꺼짐",
        inline=True,
    )
    embed.add_field(
        name="AI 말투",
        value=settings.ai_tone or "기본 (진지)",
        inline=True,
    )
    embed.add_field(
        name="알림 역할",
        value=f"<@&{settings.notify_role_id}>" if settings.notify_role_id else "꺼짐",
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

    def _persist(self, interaction: discord.Interaction) -> None:
        """투표 상태를 DB에 저장한다. (봇을 재시작해도 버튼이 살아나게)"""
        message = interaction.message
        if message is None:
            return
        try:
            storage().save_verdict(
                message.id,
                interaction.channel_id or 0,
                json.dumps(_verdict_snapshot(self.poll, self.match), ensure_ascii=False),
            )
        except Exception:
            traceback.print_exc()

    def _vote_callback(self, side: int) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def callback(interaction: discord.Interaction) -> None:
            poll = self.poll
            if interaction.user.id in poll.participants:
                await interaction.response.send_message(
                    "참가자는 관전자 투표를 할 수 없습니다.", ephemeral=True
                )
                return
            poll.votes[interaction.user.id] = side
            self._persist(interaction)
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
        if interaction.message is not None:
            try:
                storage().delete_verdict(interaction.message.id)
            except Exception:
                traceback.print_exc()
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
            tone=settings.ai_tone,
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
    _save_match_state(match)


def _finish(match: Match) -> None:
    """수동으로 키배를 끝내고 타이머를 끈다."""
    _retire(match)
    if match.timer is not None and not match.timer.done():
        match.timer.cancel()


# ---------------------------------------------------------------------------
# 진행 상태 저장·복구 (봇을 재시작해도 경기와 판정 버튼을 이어 간다)
# ---------------------------------------------------------------------------

def _player_brief(player: Player) -> dict:
    return {"id": int(player.id), "name": player.display_name}


def _match_snapshot(match: Match) -> dict:
    return {
        "channel_id": match.channel.id,
        "kind": match.kind,
        "topic": match.topic,
        "team_battle": match.team_battle,
        "round_label": match.round_label,
        "started_at": match.started_at,
        "ends_at": match.ends_at,
        "record_from": match.record_from,
        "duration_minutes": match.duration_minutes,
        "teams": [[_player_brief(p) for p in team] for team in match.teams],
        "entries": [
            [uid, [[e.content, e.attachments, e.replied_to_opponent, e.at] for e in items]]
            for uid, items in match.entries.items()
        ],
        "votes": [[uid, side] for uid, side in match.votes.items()],
        "bets": [[uid, side, amount] for uid, (side, amount) in match.bets.items()],
        "bet_names": [[uid, name] for uid, name in match.bet_names.items()],
        "prediction_message_id": match.prediction_message_id,
    }


def _save_match_state(match: Match) -> None:
    """진행 중인 경기를 DB에 저장한다. 끝난 경기는 지운다. (토너먼트 경기는 저장 안 함)"""
    if match.tournament is not None:
        return
    try:
        if match.finished:
            storage().delete_active_match(match.channel.id)
        else:
            storage().save_active_match(
                match.channel.id, json.dumps(_match_snapshot(match), ensure_ascii=False)
            )
    except Exception:
        traceback.print_exc()


def _verdict_snapshot(poll: Poll, match: Match) -> dict:
    return {
        "participants": sorted(poll.participants),
        "label_a": poll.label_a,
        "label_b": poll.label_b,
        "votes": [[uid, side] for uid, side in poll.votes.items()],
        "match": {
            "channel_id": match.channel.id,
            "kind": match.kind,
            "topic": match.topic,
            "duration_minutes": match.duration_minutes,
            "team_battle": match.team_battle,
            "teams": [[_player_brief(p) for p in team] for team in match.teams],
        },
    }


def _resolve_result(match: Match, winner: str | None) -> None:
    """토너먼트 경기 결과를 기다리는 곳에 알린다."""
    future = match.result_future
    if future is not None and not future.done():
        future.set_result(winner)


def _restore_player(guild: object, brief: dict) -> Player:
    user_id = int(brief.get("id", 0))
    member = None
    getter = getattr(guild, "get_member", None)
    if getter is not None:
        try:
            member = getter(user_id)
        except Exception:
            member = None
    if member is not None:
        return member
    return StoredPlayer(user_id, str(brief.get("name") or user_id))


def _match_from_snapshot(data: dict, channel: object) -> Match:
    guild = getattr(channel, "guild", None)
    teams = tuple(
        tuple(_restore_player(guild, brief) for brief in team)
        for team in data.get("teams", [[], []])
    )
    match = Match(
        channel=channel,  # type: ignore[arg-type]
        teams=teams,  # type: ignore[arg-type]
        topic=data.get("topic"),
        started_at=float(data.get("started_at", 0.0)),
        ends_at=float(data.get("ends_at", 0.0)),
        kind=str(data.get("kind") or "keybae"),
        team_battle=bool(data.get("team_battle")),
        record_from=float(data.get("record_from") or 0.0),
        duration_minutes=int(data.get("duration_minutes") or 0),
        round_label=str(data.get("round_label") or ""),
        prediction_message_id=data.get("prediction_message_id"),
    )
    for uid, items in data.get("entries", []):
        if int(uid) in match.entries:
            match.entries[int(uid)] = [
                Entry(
                    content=str(content),
                    attachments=int(attachments),
                    replied_to_opponent=bool(replied),
                    at=float(at),
                )
                for content, attachments, replied, at in items
            ]
    match.votes = {int(uid): int(side) for uid, side in data.get("votes", [])}
    match.bets = {
        int(uid): (int(side), int(amount))
        for uid, side, amount in data.get("bets", [])
    }
    match.bet_names = {int(uid): str(name) for uid, name in data.get("bet_names", [])}
    return match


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


def _apply_vote_bonus(
    match: Match, verdict: Verdict, ai: AIVerdict | None, bonus: int
) -> str:
    """관전자 예측 표 차이를 점수에 반영하고 표시 문구를 돌려준다."""
    if bonus <= 0 or not match.votes:
        return ""
    votes_a = sum(1 for side in match.votes.values() if side == 0)
    votes_b = len(match.votes) - votes_a
    if votes_a == votes_b:
        return f"🗳️ 관전자 예측: 🅰️ {votes_a}표 · 🅱️ {votes_b}표 (동률이라 반영 없음)"
    side = 0 if votes_a > votes_b else 1
    add = round(abs(votes_a - votes_b) * bonus, 1)
    target = verdict.a if side == 0 else verdict.b
    target.total = round(target.total + add, 1)
    diff = verdict.a.total - verdict.b.total
    verdict.winner = "tie" if abs(diff) < 0.05 else ("a" if diff > 0 else "b")
    verdict.margin = round(abs(diff), 1)
    if ai is not None:
        ai_target = ai.a if side == 0 else ai.b
        ai_target.total = round(ai_target.total + add, 1)
        ai_diff = ai.a.total - ai.b.total
        ai.winner = "tie" if abs(ai_diff) < 0.05 else ("a" if ai_diff > 0 else "b")
        ai.margin = round(abs(ai_diff), 1)
    letter = "A" if side == 0 else "B"
    return f"🗳️ 관전자 예측: 🅰️ {votes_a}표 · 🅱️ {votes_b}표 → {letter}에 +{add:g}점"


def _refund_bets(match: Match) -> str:
    """경기가 취소·강제 종료되면 판돈을 돌려준다."""
    guild_id = _guild_id_of(match.channel)
    if not match.bets or not guild_id:
        match.bets = {}
        return ""
    lines: list[str] = []
    for uid, (_side, amount) in match.bets.items():
        try:
            storage().add_points(guild_id, uid, amount)
        except Exception:
            traceback.print_exc()
        name = _shorten(match.bet_names.get(uid, str(uid)), 30)
        lines.append(f"{name} +{amount}P")
    match.bets = {}
    return "🎲 베팅 포인트 환불: " + ", ".join(lines[:15])


def _settle_bets(match: Match, winner: str) -> str:
    """판정이 나면 베팅 결과를 정산한다. (맞히면 2배, 무승부는 환불)"""
    guild_id = _guild_id_of(match.channel)
    if not match.bets or not guild_id:
        match.bets = {}
        return ""
    lines: list[str] = []
    if winner == "tie":
        for uid, (_side, amount) in match.bets.items():
            try:
                storage().add_points(guild_id, uid, amount)
            except Exception:
                traceback.print_exc()
            name = _shorten(match.bet_names.get(uid, str(uid)), 30)
            lines.append(f"{name} +{amount}P 환불")
        head = "🎲 무승부라 베팅 포인트를 모두 환불했습니다."
    else:
        win_side = 0 if winner == "a" else 1
        for uid, (side, amount) in match.bets.items():
            name = _shorten(match.bet_names.get(uid, str(uid)), 30)
            if side == win_side:
                try:
                    storage().add_points(guild_id, uid, amount * 2)
                except Exception:
                    traceback.print_exc()
                lines.append(f"🏆 {name} +{amount}P (2배 정산)")
            else:
                lines.append(f"💀 {name} -{amount}P")
        head = "🎲 베팅 결과"
    match.bets = {}
    return head + "\n" + "\n".join(lines[:20])


def _match_sender(
    match: Match, fallback: Callable[..., Awaitable[object]] | None = None
) -> Callable[..., Awaitable[object]]:
    """이 채널에 메시지를 보내는 함수를 만든다."""

    async def send(
        content: str | None = None,
        *,
        embed: discord.Embed | None = None,
        view: discord.ui.View | None = None,
    ) -> object | None:
        return await _send_message(
            match,
            content,
            embed=embed,
            view=view,
            fallback=fallback or match.fallback,
        )

    return send


async def _publish_verdict(
    send: Callable[..., Awaitable[object]],
    match: Match,
    verdict: Verdict,
    ai: AIVerdict | None,
    ai_failed: bool,
    *,
    forfeit_note: str = "",
) -> str:
    """판정 임베드와 버튼(관전자 투표·리매치)을 보내고 전적과 기보를 남긴다."""
    guild_id = _guild_id_of(match.channel)
    notes: list[str] = []
    if forfeit_note:
        notes.append(forfeit_note)
    elif guild_id and not (verdict.a.disqualified or verdict.b.disqualified):
        bonus = storage().get_settings(guild_id).vote_bonus
        vote_note = _apply_vote_bonus(match, verdict, ai, bonus)
        if vote_note:
            notes.append(vote_note)
    extra_note = "\n".join(notes)

    embed = _verdict_embed(match, verdict, ai, ai_failed, extra_note=extra_note)
    poll = Poll(
        participants=frozenset(match.participant_ids),
        label_a=_poll_label(match, 0),
        label_b=_poll_label(match, 1),
    )
    view = VerdictView(poll, match)
    sent = await send(embed=embed, view=view)
    final_winner = ai.winner if ai is not None else verdict.winner
    _record_stats(match, verdict, ai)
    _record_history(match, verdict, ai, extra_note)
    await _send_to_record_channel(match, embed)
    settle_text = _settle_bets(match, final_winner)
    if settle_text:
        try:
            await send(content=settle_text)
        except Exception:
            traceback.print_exc()
    _resolve_result(match, final_winner)
    message_id = getattr(sent, "id", None)
    if message_id is not None:
        try:
            storage().save_verdict(
                int(message_id),
                match.channel.id,
                json.dumps(_verdict_snapshot(poll, match), ensure_ascii=False),
            )
        except Exception:
            traceback.print_exc()
    return final_winner


def _side_history_detail(side: SideScore, ai_side: AISide | None) -> dict:
    categories = ai_side.categories if ai_side is not None else side.categories
    total = ai_side.total if ai_side is not None else side.total
    best = (ai_side.best_line if ai_side is not None and ai_side.best_line else side.best_line) or ""
    return {
        "total": round(float(total), 1),
        "categories": {str(key): round(float(value), 1) for key, value in categories.items()},
        "best": str(best)[:300],
        "notes": list(side.notes) if ai_side is None else [],
        "disqualified": bool(side.disqualified),
        "messages": int(side.message_count),
        "chars": int(side.char_count),
    }


def _record_history(
    match: Match, verdict: Verdict, ai: AIVerdict | None, extra_note: str = ""
) -> None:
    """판결 한 줄을 `/기보`에 보여 줄 기록으로 쌓는다."""
    guild_id = _guild_id_of(match.channel)
    if not guild_id:
        return
    kind = "team" if match.team_battle else match.kind
    detail = json.dumps(
        {
            "summary": (ai.summary if ai is not None else verdict.summary)[:800],
            "highlight": (ai.highlight if ai is not None else "")[:300],
            "note": extra_note[:400],
            "round_label": match.round_label,
            "a": _side_history_detail(verdict.a, ai.a if ai is not None else None),
            "b": _side_history_detail(verdict.b, ai.b if ai is not None else None),
        },
        ensure_ascii=False,
    )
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
        detail=detail,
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
) -> str | None:
    """키배를 끝내고 판정 결과를 보낸다. 양쪽 발언이 없으면 판정 없이 끝낸다."""
    _retire(match)
    entries_a = match.side_entries(0)
    entries_b = match.side_entries(1)
    if not entries_a and not entries_b:
        await _send_message(match, empty_text, fallback=fallback)
        _resolve_result(match, None)
        return None
    if cut_text:
        await _send_message(match, cut_text, fallback=fallback)
    verdict, ai, ai_failed = await _judge_match(match)
    return await _publish_verdict(_match_sender(match, fallback), match, verdict, ai, ai_failed)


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


# ---------------------------------------------------------------------------
# 관전자 예측·기권
# ---------------------------------------------------------------------------

def _prediction_embed(match: Match) -> discord.Embed:
    votes_a = sum(1 for side in match.votes.values() if side == 0)
    votes_b = len(match.votes) - votes_a
    topic = _shorten(match.topic, 200) if match.topic else "자유 주제"
    bonus = storage().get_settings(_guild_id_of(match.channel)).vote_bonus
    return discord.Embed(
        title="🗳️ 관전자 예측 투표",
        description=(
            f"**주제:** {topic}\n"
            f"참가자가 아닌 사람은 누가 이길지 예측할 수 있습니다. "
            f"표 차이 1표당 **{bonus}점**이 최종 점수에 반영됩니다.\n\n"
            f"🅰️ {_poll_label(match, 0)} **{votes_a}표** · "
            f"🅱️ {_poll_label(match, 1)} **{votes_b}표**"
        ),
        color=discord.Color.blurple(),
    )


class PredictionView(discord.ui.View):
    """경기 중 관전자 예측 투표 버튼."""

    def __init__(self, match: Match) -> None:
        super().__init__(timeout=None)
        self.match = match
        for side in (0, 1):
            label = _poll_label(match, side)
            button = discord.ui.Button(
                label=f"{'🅰️' if side == 0 else '🅱️'} {label}"[:80],
                style=discord.ButtonStyle.primary if side == 0 else discord.ButtonStyle.secondary,
            )
            button.callback = self._callback(side)
            self.add_item(button)

    def _callback(self, side: int) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def callback(interaction: discord.Interaction) -> None:
            match = self.match
            if match.finished or matches.get(match.channel.id) is not match:
                await interaction.response.send_message("이미 끝난 경기입니다.", ephemeral=True)
                return
            if interaction.user.id in match.participant_ids:
                await interaction.response.send_message(
                    "참가자는 예측 투표를 할 수 없습니다.", ephemeral=True
                )
                return
            match.votes[interaction.user.id] = side
            _save_match_state(match)
            label = _poll_label(match, side)
            await interaction.response.send_message(
                f"🗳️ **{label}** 예측에 투표했습니다. (바꿀 수 있습니다)", ephemeral=True
            )
            message = interaction.message
            if message is not None:
                try:
                    await message.edit(embed=_prediction_embed(match))
                except discord.HTTPException:
                    pass

        return callback


async def _maybe_start_prediction(match: Match) -> None:
    """설정의 관전자 예측 점수가 켜져 있으면 예측 투표를 띄운다."""
    guild_id = _guild_id_of(match.channel)
    if not guild_id or storage().get_settings(guild_id).vote_bonus <= 0:
        return
    try:
        message = await _send_message(
            match,
            embed=_prediction_embed(match),
            view=PredictionView(match),
            fallback=match.fallback,
        )
    except Exception:
        traceback.print_exc()
        return
    message_id = getattr(message, "id", None)
    if message_id is not None:
        match.prediction_message_id = int(message_id)
        _save_match_state(match)


async def _forfeit_match(match: Match, player: Player) -> None:
    """참가자가 기권하면 상대 승리로 바로 판정한다."""
    if match.finished:
        return
    _finish(match)
    side = 0 if player.id in {p.id for p in match.teams[0]} else 1
    winner = "b" if side == 0 else "a"
    label = _KIND_LABELS.get(match.kind, "키배")
    name = discord.utils.escape_markdown(player.display_name)
    guild_id = _guild_id_of(match.channel)
    rules = _rules_for_guild(
        guild_id,
        kanta=match.kind == "kanta",
        jangae=match.kind == "jangae",
        geunseong=match.kind == "geunseong",
        window_start=match.started_at,
        window_end=match.ends_at,
    )
    verdict = judge(match.side_entries(0), match.side_entries(1), rules=rules)
    opponent_name = discord.utils.escape_markdown(_side_ai_name(match, 1 - side))
    verdict.winner = winner  # type: ignore[assignment]
    verdict.margin = round(abs(verdict.a.total - verdict.b.total), 1)
    verdict.summary = f"{name}님이 기권해 {opponent_name}이(가) 승리로 처리되었습니다."
    note = f"🏳️ **{name}**님 기권 — {opponent_name} 승리"
    try:
        await _send_message(
            match,
            f"🏳️ **{name}**님이 기권했습니다. {label}를 종료하고 판정합니다.",
            fallback=match.fallback,
        )
        await _publish_verdict(
            _match_sender(match), match, verdict, None, False, forfeit_note=note
        )
    except Exception:
        traceback.print_exc()


async def _resume_match(match: Match) -> None:
    """봇 재시작 뒤 남은 시간만큼 기다렸다가 자동으로 판정한다."""
    try:
        delay = match.ends_at - time.time()
        if delay > 0:
            await asyncio.sleep(delay)
        label = _KIND_LABELS.get(match.kind, "키배")
        if match.kind in TIMED_KINDS:
            await _conclude(
                match,
                f"⏰ **컷!** {label}가 끝났습니다. 지금부터 판정합니다.",
                f"⏰ **컷!** {label}가 끝났습니다. 양쪽 모두 발언이 없어 판정 없이 종료합니다.",
                match.fallback,
            )
        else:
            await _conclude(
                match,
                "",
                "⏰ 키배 시간이 끝났습니다. 양쪽 모두 발언이 없어 판정 없이 종료합니다.",
                match.fallback,
            )
    except asyncio.CancelledError:
        raise
    except Exception:
        traceback.print_exc()
    finally:
        if not match.finished:
            _retire(match)


def _tournament_embed(t: Tournament) -> discord.Embed:
    lines = [
        f"**주최:** {t.host.mention}",
        f"**방식:** 칸타 · {t.minutes}분 · 과거 언급 실격",
        f"**인원:** {len(t.players)}/{MAX_TOURNAMENT_PLAYERS}",
        "",
    ]
    if t.players:
        lines.append("**참가자**")
        for index, player in enumerate(t.players, 1):
            lines.append(f"{index}. {_shorten(player.display_name, 30)}")
    else:
        lines.append("아직 참가자가 없습니다.")
    lines.append("")
    lines.append("🙋 **참가**로 신청하고, 주최자가 ▶️ **시작**을 누르면 대진표가 만들어집니다. (2~8명, 싱글 토너먼트)")
    return discord.Embed(
        title="🏟️ 토너먼트 참가 신청",
        description="\n".join(lines),
        color=discord.Color.blurple(),
    )


def _tournament_started_embed(t: Tournament) -> discord.Embed:
    names = ", ".join(_shorten(player.display_name, 20) for player in t.players)
    return discord.Embed(
        title="🏟️ 토너먼트 시작!",
        description=(
            f"**참가자:** {names}\n\n"
            f"곧 1라운드가 시작됩니다. 경기는 칸타 규칙({t.minutes}분)으로 진행하고, "
            "비긴 경기는 다시 겨룹니다."
        ),
        color=discord.Color.green(),
    )


def _tournament_cancelled_embed() -> discord.Embed:
    return discord.Embed(
        title="🛑 토너먼트 취소됨",
        description="토너먼트가 취소되었습니다.",
        color=discord.Color.dark_gray(),
    )


def _t_pair(players: list[Player]) -> list[tuple[Player | None, Player | None]]:
    """참가자 목록을 대진표 한 라운드로 묶는다. 부족한 자리는 부전승(None)."""
    size = 1
    while size < len(players):
        size *= 2
    seeded: list[Player | None] = list(players) + [None] * (size - len(players))
    return [(seeded[i], seeded[i + 1]) for i in range(0, size, 2)]


def _cancel_tournament(t: Tournament) -> None:
    t.cancelled = True
    if tournaments.get(t.channel.id) is t:
        tournaments.pop(t.channel.id, None)
    match = matches.get(t.channel.id)
    if match is not None and match.tournament is t:
        _finish(match)
        _refund_bets(match)
        _resolve_result(match, None)


class TournamentView(discord.ui.View):
    """토너먼트 참가 신청·시작·취소 버튼."""

    def __init__(self, t: Tournament) -> None:
        super().__init__(timeout=None)
        self.tournament = t
        self.join_button = discord.ui.Button(
            label="참가", emoji="🙋", style=discord.ButtonStyle.success
        )
        self.leave_button = discord.ui.Button(
            label="나가기", emoji="🚪", style=discord.ButtonStyle.secondary
        )
        self.start_button = discord.ui.Button(
            label="시작", emoji="▶️", style=discord.ButtonStyle.primary
        )
        self.cancel_button = discord.ui.Button(
            label="취소", emoji="🛑", style=discord.ButtonStyle.danger
        )
        self.join_button.callback = self._join
        self.leave_button.callback = self._leave
        self.start_button.callback = self._start
        self.cancel_button.callback = self._cancel
        for button in (
            self.join_button,
            self.leave_button,
            self.start_button,
            self.cancel_button,
        ):
            self.add_item(button)

    def _active(self) -> bool:
        t = self.tournament
        return not t.cancelled and not t.started and tournaments.get(t.channel.id) is t

    async def _refresh(self) -> None:
        t = self.tournament
        if t.message is not None:
            try:
                await t.message.edit(embed=_tournament_embed(t), view=self)
            except discord.HTTPException:
                pass

    async def _join(self, interaction: discord.Interaction) -> None:
        t = self.tournament
        if not self._active():
            await interaction.response.send_message(
                "이미 시작했거나 끝난 토너먼트입니다.", ephemeral=True
            )
            return
        if interaction.user.bot:
            await interaction.response.send_message("봇은 참가할 수 없습니다.", ephemeral=True)
            return
        if any(player.id == interaction.user.id for player in t.players):
            await interaction.response.send_message("이미 참가했습니다.", ephemeral=True)
            return
        if len(t.players) >= MAX_TOURNAMENT_PLAYERS:
            await interaction.response.send_message(
                f"참가 인원이 가득 찼습니다. (최대 {MAX_TOURNAMENT_PLAYERS}명)", ephemeral=True
            )
            return
        t.players.append(interaction.user)
        await interaction.response.send_message("🙋 참가했습니다!", ephemeral=True)
        await self._refresh()

    async def _leave(self, interaction: discord.Interaction) -> None:
        t = self.tournament
        if not self._active():
            await interaction.response.send_message(
                "이미 시작했거나 끝난 토너먼트입니다.", ephemeral=True
            )
            return
        if not any(player.id == interaction.user.id for player in t.players):
            await interaction.response.send_message("참가하지 않았습니다.", ephemeral=True)
            return
        t.players = [player for player in t.players if player.id != interaction.user.id]
        await interaction.response.send_message("🚪 나갔습니다.", ephemeral=True)
        await self._refresh()

    async def _start(self, interaction: discord.Interaction) -> None:
        t = self.tournament
        if not self._active():
            await interaction.response.send_message(
                "이미 시작했거나 끝난 토너먼트입니다.", ephemeral=True
            )
            return
        if interaction.user.id != t.host.id:
            await interaction.response.send_message(
                "주최자만 토너먼트를 시작할 수 있습니다.", ephemeral=True
            )
            return
        if len(t.players) < 2:
            await interaction.response.send_message(
                "참가자가 2명 이상이어야 시작할 수 있습니다.", ephemeral=True
            )
            return
        t.started = True
        for button in (
            self.join_button,
            self.leave_button,
            self.start_button,
            self.cancel_button,
        ):
            button.disabled = True
        await interaction.response.edit_message(embed=_tournament_started_embed(t), view=self)
        asyncio.create_task(_run_tournament(t))

    async def _cancel(self, interaction: discord.Interaction) -> None:
        t = self.tournament
        if interaction.user.id != t.host.id:
            await interaction.response.send_message(
                "주최자만 토너먼트를 취소할 수 있습니다.", ephemeral=True
            )
            return
        if t.cancelled:
            await interaction.response.send_message("이미 취소한 토너먼트입니다.", ephemeral=True)
            return
        was_started = t.started
        _cancel_tournament(t)
        try:
            await interaction.response.edit_message(embed=_tournament_cancelled_embed(), view=None)
        except discord.HTTPException:
            pass
        if was_started:
            try:
                await t.channel.send("🛑 토너먼트가 취소되었습니다.")
            except discord.HTTPException:
                pass


async def _run_tournament(t: Tournament) -> None:
    """싱글 토너먼트 대진표를 만들고 경기를 차례로 진행한다."""
    try:
        players: list[Player] = list(t.players)
        while len(players) > 1 and not t.cancelled:
            pairs = _t_pair(players)
            pairs_count = len(pairs)
            if pairs_count == 1:
                round_title = "결승"
            elif pairs_count == 2:
                round_title = "준결승"
            else:
                round_title = f"{pairs_count * 2}강"
            lines: list[str] = []
            for p, q in pairs:
                if p is None and q is None:
                    continue
                if q is None:
                    lines.append(f"{_shorten(p.display_name, 20)} — 부전승")  # type: ignore[union-attr]
                elif p is None:
                    lines.append(f"{_shorten(q.display_name, 20)} — 부전승")
                else:
                    lines.append(f"{_shorten(p.display_name, 20)} **vs** {_shorten(q.display_name, 20)}")
            try:
                await t.channel.send(
                    embed=discord.Embed(
                        title=f"🏟️ 토너먼트 · {round_title}",
                        description="\n".join(lines) or "경기 없음",
                        color=discord.Color.blurple(),
                    )
                )
            except discord.HTTPException:
                pass
            winners: list[Player] = []
            for index, (p, q) in enumerate(pairs, 1):
                if t.cancelled:
                    return
                if p is None and q is None:
                    continue
                if q is None:
                    winners.append(p)  # type: ignore[arg-type]
                    continue
                if p is None:
                    winners.append(q)
                    continue
                label = (
                    f"토너먼트 {round_title}"
                    if pairs_count == 1
                    else f"토너먼트 {round_title} {index}경기"
                )
                winner = await _play_tournament_match(t, p, q, label)
                if t.cancelled:
                    return
                if winner is not None:
                    winners.append(winner)
            players = winners
        if t.cancelled or not players:
            return
        t.champion = players[0]
        try:
            await t.channel.send(
                embed=discord.Embed(
                    title="🏆 토너먼트 우승!",
                    description=f"**{t.champion.mention}**님이 토너먼트에서 우승했습니다!",
                    color=discord.Color.gold(),
                )
            )
        except discord.HTTPException:
            pass
    except asyncio.CancelledError:
        raise
    except Exception:
        traceback.print_exc()
    finally:
        if tournaments.get(t.channel.id) is t:
            tournaments.pop(t.channel.id, None)


async def _play_tournament_match(
    t: Tournament, p: Player, q: Player, label: str
) -> Player | None:
    """토너먼트 한 경기를 칸타로 진행하고 이긴 사람을 돌려준다."""
    while not t.cancelled:
        start_at = time.time() + COUNTDOWN_SECONDS
        match = Match(
            channel=t.channel,
            teams=((p,), (q,)),
            topic=label,
            started_at=start_at,
            ends_at=start_at + t.minutes * 60,
            kind="kanta",
            record_from=start_at,
            duration_minutes=t.minutes,
            round_label=label,
            tournament=t,
        )
        match.result_future = asyncio.get_running_loop().create_future()
        matches[t.channel.id] = match
        panel = await _send_message(match, embed=_countdown_embed(match, COUNTDOWN_SECONDS))
        match.panel = panel  # type: ignore[assignment]
        match.timer = asyncio.create_task(_run_kanta(match, panel, t.minutes, None))  # type: ignore[arg-type]
        winner = await match.result_future
        if t.cancelled or winner is None:
            continue
        if winner == "a":
            return p
        if winner == "b":
            return q
        try:
            await t.channel.send(
                f"🤝 {_shorten(p.display_name, 20)} vs {_shorten(q.display_name, 20)} 무승부! 다시 겨룹니다."
            )
        except discord.HTTPException:
            pass
    return None


# ---------------------------------------------------------------------------
# 예약 도전장
# ---------------------------------------------------------------------------

def _parse_reserved_time(text: str) -> float | None:
    """'HH:MM' (KST 24시간)을 다음에 오는 시각(unix time)으로 바꾼다. 형식이 틀리면 None."""
    found = re.fullmatch(r"\s*(\d{1,2})\s*[:시]\s*(\d{1,2})\s*분?\s*", text)
    if found is None:
        return None
    hour, minute = int(found.group(1)), int(found.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    now = datetime.now(KST)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target.timestamp()


async def _post_challenge(
    channel: discord.TextChannel | discord.Thread,
    *,
    challenger: Player,
    opponent: Player,
    kind: str,
    topic: str | None,
    minutes: int = 0,
) -> Challenge | None:
    """상호작용 없이 채널에 도전장을 보낸다. (예약 도전장)"""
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
    try:
        message = await channel.send(embed=_challenge_embed(challenge), view=view)
    except Exception:
        if challenges.get(channel.id) is challenge:
            challenges.pop(channel.id, None)
        raise
    challenge.message = message
    return challenge


async def _fire_reservation(reservation_id: int) -> None:
    reservation = storage().get_reservation(reservation_id)
    if reservation is None:
        return
    try:
        channel = bot.get_channel(reservation.channel_id)
        if channel is None:
            try:
                channel = await bot.fetch_channel(reservation.channel_id)
            except (discord.HTTPException, ValueError):
                channel = None
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return
        if channel.id in matches or channel.id in challenges or channel.id in tournaments:
            await channel.send(
                "⏰ 예약 도전장을 보내려 했지만 이 채널에 이미 진행 중인 경기나 도전장이 있어 보내지 못했습니다."
            )
            return
        guild = getattr(channel, "guild", None)
        challenger = _restore_player(
            guild, {"id": reservation.challenger_id, "name": reservation.challenger_name}
        )
        opponent = _restore_player(
            guild, {"id": reservation.opponent_id, "name": reservation.opponent_name}
        )
        if getattr(opponent, "bot", False):
            return
        await _post_challenge(
            channel,
            challenger=challenger,
            opponent=opponent,
            kind="keybae",
            topic=reservation.topic or None,
        )
    except Exception:
        traceback.print_exc()
    finally:
        storage().delete_reservation(reservation_id)


async def _await_reservation(reservation_id: int) -> None:
    """예약 시각이 되면 도전장을 보낸다."""
    try:
        while True:
            reservation = storage().get_reservation(reservation_id)
            if reservation is None:
                return
            delay = reservation.at - time.time()
            if delay <= 0:
                break
            await asyncio.sleep(delay)
        await _fire_reservation(reservation_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        traceback.print_exc()
    finally:
        _reservation_tasks.pop(reservation_id, None)


def _schedule_reservation(reservation_id: int) -> None:
    task = _reservation_tasks.get(reservation_id)
    if task is not None and not task.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _reservation_tasks[reservation_id] = loop.create_task(_await_reservation(reservation_id))


def _restore_reservations() -> None:
    """예약 도전장 타이머를 다시 건다. 너무 오래 지난 예약은 지운다."""
    now = time.time()
    for reservation in storage().list_reservations():
        if reservation.at < now - 600:
            storage().delete_reservation(reservation.id)
            continue
        _schedule_reservation(reservation.id)


async def _restore_state() -> None:
    """봇이 켜지면 DB에 남은 진행 중인 경기·판정 버튼·예약을 되살린다."""
    global _state_restored
    if _state_restored:
        return
    _state_restored = True
    for channel_id, raw in storage().all_active_matches():
        try:
            data = json.loads(raw)
            channel = bot.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await bot.fetch_channel(channel_id)
                except (discord.HTTPException, ValueError):
                    channel = None
            if not isinstance(channel, (discord.TextChannel, discord.Thread)) or channel.id in matches:
                storage().delete_active_match(channel_id)
                continue
            match = _match_from_snapshot(data, channel)
            matches[channel.id] = match
            if match.prediction_message_id:
                try:
                    bot.add_view(PredictionView(match), message_id=match.prediction_message_id)
                except Exception:
                    traceback.print_exc()
            match.timer = asyncio.create_task(_resume_match(match))
            print(f"[복구] 진행 중이던 경기를 되살렸습니다: 채널 {channel_id} ({match.kind})")
        except Exception:
            traceback.print_exc()

    for message_id, channel_id, raw in storage().all_verdicts():
        try:
            data = json.loads(raw)
            poll = Poll(
                participants=frozenset(int(uid) for uid in data.get("participants", [])),
                label_a=str(data.get("label_a", "A")),
                label_b=str(data.get("label_b", "B")),
                votes={int(uid): int(side) for uid, side in data.get("votes", [])},
            )
            info = data.get("match") or {}
            teams_list = info.get("teams") or [[], []]
            while len(teams_list) < 2:
                teams_list.append([])
            teams = tuple(
                tuple(
                    StoredPlayer(int(brief.get("id", 0)), str(brief.get("name") or ""))
                    for brief in team
                )
                for team in teams_list[:2]
            )
            fake_channel = SimpleNamespace(id=int(info.get("channel_id") or channel_id), guild=None)
            fake_match = Match(
                channel=fake_channel,  # type: ignore[arg-type]
                teams=teams,  # type: ignore[arg-type]
                topic=info.get("topic"),
                started_at=0.0,
                ends_at=0.0,
                kind=str(info.get("kind") or "keybae"),
                team_battle=bool(info.get("team_battle")),
                duration_minutes=int(info.get("duration_minutes") or 0),
            )
            bot.add_view(VerdictView(poll, fake_match), message_id=message_id)
        except Exception:
            traceback.print_exc()
    _restore_reservations()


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
        _save_match_state(match)
        await _maybe_start_prediction(match)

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
                match,
                content=_notify_mention(_guild_id_of(channel)),
                embed=_countdown_embed(match, COUNTDOWN_SECONDS),
                fallback=fallback,
            )
            match.panel = panel  # type: ignore[assignment]
            _save_match_state(match)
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
        await _send_message(
            match,
            content=_notify_mention(_guild_id_of(channel)),
            embed=_start_embed(match),
            fallback=fallback,
        )
        _save_match_state(match)
        await _maybe_start_prediction(match)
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
    if channel.id in tournaments:
        return None, "이 채널에는 진행 중인 토너먼트가 있습니다. 끝나거나 취소된 뒤에 열어 주세요."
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
        topic=_resolve_topic(주제),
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
        topic=_resolve_topic(주제),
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
        topic=_resolve_topic(주제),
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
        topic=_resolve_topic(주제),
        minutes=minutes,
    )


@bot.tree.command(name="주제", description="랜덤 주제를 하나 뽑아 줍니다.")
async def kb_topic(interaction: discord.Interaction) -> None:
    embed = discord.Embed(
        title="🎲 랜덤 주제",
        description=(
            f"**{_pick_topic()}**\n\n"
            "`/키배`, `/칸타` 등의 주제에 `랜덤`을 넣어도 무작위 주제가 나옵니다."
        ),
        color=discord.Color.blurple(),
    )
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="속도전", description="속도전 도전장을 보냅니다. 60초· 1인 1발언(300자)으로 겨룹니다.")
@app_commands.describe(상대="맞붙을 상대", 주제="키배 주제 (선택, '랜덤'이면 무작위)")
@app_commands.guild_only()
async def speed_start(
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
        kind="speed",
        topic=_resolve_topic(주제),
        minutes=1,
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
        topic=_resolve_topic(주제),
        started_at=now,
        ends_at=now + _match_minutes_for(interaction.guild_id or 0) * 60,
        team_battle=True,
        fallback=_followup_sender(interaction),
    )
    matches[channel.id] = match
    try:
        await interaction.response.send_message(
            content=_notify_mention(interaction.guild_id or 0), embed=_start_embed(match)
        )
    except Exception:
        _retire(match)  # 시작 안내를 못 보냈으면 채널을 잠그지 않는다
        raise
    _save_match_state(match)
    await _warn_missing_permissions(interaction, channel)
    await _maybe_start_prediction(match)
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
    await _publish_verdict(_followup_sender(interaction), match, verdict, ai, ai_failed)


@bot.tree.command(
    name="키배취소",
    description="진행 중인 키배·칸타·장애타·근성타·속도전·도전장·토너먼트를 취소합니다.",
)
@app_commands.guild_only()
async def kb_cancel(interaction: discord.Interaction) -> None:
    cid = interaction.channel_id or 0
    match = matches.get(cid)
    if match is not None:
        if match.tournament is not None:
            if interaction.user.id != match.tournament.host.id:
                await interaction.response.send_message(
                    "토너먼트 경기는 주최자만 취소할 수 있습니다.", ephemeral=True
                )
                return
            _cancel_tournament(match.tournament)
            await interaction.response.send_message("🛑 토너먼트를 취소했습니다.")
            return
        if interaction.user.id not in match.participant_ids:
            await interaction.response.send_message("키배 참가자만 취소할 수 있습니다.", ephemeral=True)
            return
        _finish(match)
        refund = _refund_bets(match)
        if match.kind in TIMED_KINDS:
            text = f"🛑 {_KIND_LABELS[match.kind]}가 취소되었습니다."
        else:
            text = "🛑 키배가 취소되었습니다."
        if refund:
            text += f"\n{refund}"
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

    tournament = tournaments.get(cid)
    if tournament is not None:
        if interaction.user.id != tournament.host.id:
            await interaction.response.send_message(
                "토너먼트 주최자만 취소할 수 있습니다.", ephemeral=True
            )
            return
        _cancel_tournament(tournament)
        await interaction.response.send_message("🛑 토너먼트를 취소했습니다.")
        try:
            if tournament.message is not None:
                await tournament.message.edit(embed=_tournament_cancelled_embed(), view=None)
        except discord.HTTPException:
            pass
        return

    await interaction.response.send_message("이 채널에는 진행 중인 키배가 없습니다.", ephemeral=True)


@bot.tree.command(name="기권", description="진행 중인 경기에서 기권합니다. 상대가 승리로 처리됩니다.")
@app_commands.guild_only()
async def kb_forfeit(interaction: discord.Interaction) -> None:
    match = matches.get(interaction.channel_id or 0)
    if match is None:
        await interaction.response.send_message("이 채널에는 진행 중인 경기가 없습니다.", ephemeral=True)
        return
    if interaction.user.id not in match.participant_ids:
        await interaction.response.send_message("참가자만 기권할 수 있습니다.", ephemeral=True)
        return
    if match.finished:
        await interaction.response.send_message("이미 끝난 경기입니다.", ephemeral=True)
        return
    await interaction.response.defer()
    await _forfeit_match(match, interaction.user)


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
    streak = f"\n🔥 현재 **{stats.current_streak}연승** 중 · 최고 **{stats.best_streak}연승**" if stats.current_streak >= 2 else f"\n🔥 최고 **{stats.best_streak}연승**"
    embed.description = (
        f"🏆 {stats.wins}승 · 💀 {stats.losses}패 · 🤝 {stats.ties}무  (총 {stats.rounds}판)\n"
        f"승률 **{stats.win_rate:.1f}%** · 평균 점수 **{stats.avg_score:.1f}점**"
        f"{streak}"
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
    earned = _achievements(stats)
    embed.add_field(
        name="업적",
        value=" · ".join(earned) if earned else "아직 업적이 없습니다.",
        inline=False,
    )
    embed.set_footer(text="팀전은 팀 점수를 각자에게 기록합니다. 타입은 규칙 기반 판독 결과를 쌓습니다. 기권·실격 패배도 전적에 들어갑니다.")
    await interaction.response.send_message(embed=embed)


def _achievements(stats: UserStats) -> list[str]:
    """전적에서 계산하는 업적 목록."""
    earned: list[str] = []
    if stats.wins >= 1:
        earned.append("🎖️ 첫 승리")
    if stats.best_streak >= 3:
        earned.append("🔥 3연승")
    if stats.best_streak >= 5:
        earned.append("⚡ 5연승")
    if stats.best_streak >= 10:
        earned.append("👑 10연승")
    if stats.rounds >= 10:
        earned.append("🥊 10판 돌파")
    if stats.rounds >= 50:
        earned.append("🏟️ 50판 돌파")
    if stats.rounds >= 10 and stats.win_rate >= 70:
        earned.append("🎯 승률 70%+")
    if stats.rounds >= 20 and stats.avg_score >= 60:
        earned.append("💯 평균 60점+")
    return earned


@bot.tree.command(name="랭킹", description="서버의 키배 랭킹 TOP 10을 보여 줍니다.")
@app_commands.describe(이번달="이번 달(시즌) 기록만 볼지 선택")
@app_commands.guild_only()
async def kb_ranking(interaction: discord.Interaction, 이번달: bool = False) -> None:
    guild = interaction.guild
    guild_id = interaction.guild_id or 0
    season = current_season()
    if 이번달:
        rows = storage().top_season_stats(guild_id, season, 10)
    else:
        rows = storage().top_stats(guild_id, 10)
    if not rows:
        message = (
            f"이번 달({season}) 랭킹 기록이 아직 없습니다."
            if 이번달
            else "아직 랭킹 기록이 없습니다. 키배를 한 판 끝내면 쌓입니다."
        )
        await interaction.response.send_message(message, ephemeral=True)
        return

    medals = ("🥇", "🥈", "🥉")
    lines: list[str] = []
    for rank, (user_id, st) in enumerate(rows, 1):
        member = guild.get_member(user_id) if guild is not None else None
        name = discord.utils.escape_markdown(member.display_name if member is not None else str(user_id))
        mark = medals[rank - 1] if rank <= 3 else f"**{rank}.**"
        streak = f" · 🔥{st.current_streak}연승" if st.current_streak >= 2 else ""
        lines.append(
            f"{mark} {name} — {st.wins}승 {st.losses}패 {st.ties}무 · "
            f"승률 {st.win_rate:.0f}% · 평균 {st.avg_score:.1f}점{streak}"
        )
    if 이번달:
        embed = discord.Embed(
            title=f"🏆 이번 달 랭킹 TOP 10 ({season})",
            description="\n".join(lines),
            color=discord.Color.gold(),
        )
        embed.set_footer(text="이번 달 기록만 셉니다. 시즌은 매달 1일에 새로 시작합니다.")
    else:
        embed = discord.Embed(title="🏆 키배 랭킹 TOP 10", description="\n".join(lines), color=discord.Color.gold())
        embed.set_footer(text="전체 누적 기록 · 승리 수 → 패배 적은 순 → 누적 점수 순")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="시즌초기화", description="이번 달 시즌 랭킹 기록을 지웁니다. (관리자 전용)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def kb_reset_season(interaction: discord.Interaction) -> None:
    permissions = getattr(interaction.user, "guild_permissions", None)
    if permissions is None or not permissions.manage_guild:
        await interaction.response.send_message("서버 관리자만 쓸 수 있습니다.", ephemeral=True)
        return
    season = current_season()
    removed = storage().reset_season(interaction.guild_id or 0, season)
    await interaction.response.send_message(
        f"🧹 이번 달({season}) 시즌 기록 {removed}개를 지웠습니다. 전체 누적 전적과 기보는 그대로입니다."
    )


def _history_detail_embed(record: MatchRecord) -> discord.Embed:
    """기보 한 판 상세 임베드."""
    kind = _KIND_LABELS.get(record.kind, record.kind)
    mode = "🤖 AI 심판" if record.mode == "ai" else "⚙️ 규칙 기반"
    if record.winner == "tie":
        head = "🤝 **무승부**"
    elif record.winner == "a":
        head = f"🏆 **{_shorten(record.team_a, 40)} 승**"
    else:
        head = f"🏆 **{_shorten(record.team_b, 40)} 승**"
    topic = _shorten(record.topic, 200) if record.topic else "자유 주제"
    lines = [
        f"<t:{int(record.recorded_at)}:f> · {kind} · {mode}",
        f"**주제:** {topic}",
        head,
        f"점수 **{record.score_a:.1f} : {record.score_b:.1f}** (차이 {record.margin:.1f})",
    ]
    embed = discord.Embed(
        title=f"📜 기보 #{record.record_id} · {kind}",
        description="\n".join(lines),
        color=discord.Color.gold(),
    )
    detail: dict = {}
    if record.detail:
        try:
            loaded = json.loads(record.detail)
            if isinstance(loaded, dict):
                detail = loaded
        except json.JSONDecodeError:
            detail = {}
    if not detail:
        embed.add_field(
            name=f"A · {_shorten(record.team_a, 40)}",
            value=f"총점 **{record.score_a:.1f}점**",
            inline=False,
        )
        embed.add_field(
            name=f"B · {_shorten(record.team_b, 40)}",
            value=f"총점 **{record.score_b:.1f}점**",
            inline=False,
        )
        embed.set_footer(text="예전 기록이라 상세 점수는 없습니다.")
        return embed
    summary = str(detail.get("summary") or "")
    if summary:
        embed.description += f"\n{_ai_text(summary, 800)}"
    highlight = str(detail.get("highlight") or "")
    if highlight:
        embed.description += f"\n🎯 한 방: {_ai_text(highlight, 250)}"
    note = str(detail.get("note") or "")
    if note:
        embed.description += f"\n{_ai_text(note, 400)}"
    for side_key, letter in (("a", "A"), ("b", "B")):
        side = detail.get(side_key)
        if not isinstance(side, dict):
            continue
        side_lines: list[str] = []
        if side.get("disqualified"):
            side_lines.append("🚫 **실격**")
        categories = side.get("categories") or {}
        if isinstance(categories, dict):
            for label, value in categories.items():
                emoji, maximum = _CATEGORY_DISPLAY.get(str(label), ("•", 0))
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    number = 0.0
                side_lines.append(f"{emoji} {label} **{number:.1f}**/{maximum}")
        side_lines.append(
            f"총점 **{float(side.get('total', 0.0)):.1f}점** · "
            f"발언 {int(side.get('messages', 0))}개 · {int(side.get('chars', 0))}자"
        )
        best = str(side.get("best") or "")
        if best:
            side_lines.append(f"💬 베스트 발언: \"{_shorten(best, 90)}\"")
        notes = side.get("notes") or []
        if isinstance(notes, list) and notes:
            side_lines.append("📝 " + ", ".join(str(item) for item in notes))
        name = record.team_a if side_key == "a" else record.team_b
        embed.add_field(
            name=f"{letter} · {_shorten(name, 40)}",
            value="\n".join(side_lines),
            inline=False,
        )
    embed.set_footer(text="이 판의 판정 내용을 다시 보여 줍니다.")
    return embed


@bot.tree.command(name="기보", description="서버의 최근 판결 기록을 보여 줍니다.")
@app_commands.describe(번호="한 판의 상세 내용을 볼 기록 번호 (선택)")
@app_commands.guild_only()
async def kb_history(interaction: discord.Interaction, 번호: int | None = None) -> None:
    guild_id = interaction.guild_id or 0
    if 번호 is not None:
        record = storage().history_by_id(guild_id, 번호)
        if record is None:
            await interaction.response.send_message(
                "해당 번호의 기보가 없습니다. `/기보`로 번호를 확인해 주세요.", ephemeral=True
            )
            return
        await interaction.response.send_message(embed=_history_detail_embed(record))
        return
    rows = storage().recent_history(guild_id, HISTORY_LIMIT)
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
            f"`#{record.record_id}` <t:{int(record.recorded_at)}:d> · {kind} · {mode} — **{head}**\n"
            f"점수 {record.score_a:.1f} : {record.score_b:.1f} · 주제: {topic}"
        )
    embed = discord.Embed(
        title="📜 최근 판결 기록",
        description="\n\n".join(lines),
        color=discord.Color.gold(),
    )
    embed.set_footer(
        text=f"최근 {HISTORY_LIMIT}판까지 보여 줍니다. `/기보 번호:<번호>`로 한 판을 자세히 볼 수 있습니다."
    )
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="포인트", description="가상 포인트 잔액을 보여 줍니다.")
@app_commands.describe(유저="잔액을 볼 유저 (선택, 기본은 나)")
@app_commands.guild_only()
async def kb_points(interaction: discord.Interaction, 유저: discord.Member | None = None) -> None:
    target = 유저 or interaction.user
    guild_id = interaction.guild_id or 0
    balance = storage().get_points(guild_id, target.id)
    name = discord.utils.escape_markdown(target.display_name)
    embed = discord.Embed(
        title=f"🎯 {name}의 포인트",
        description=(
            f"잔액: **{balance}P**\n\n"
            "경기가 진행 중일 때 `/베팅 선택:A 금액:100`처럼 승자에게 걸 수 있습니다.\n"
            "맞히면 건 만큼 두 배로 돌려받고, 틀리면 잃습니다. 무승부·취소는 환불됩니다.\n"
            f"처음 시작 잔액은 {DEFAULT_POINTS}P입니다."
        ),
        color=discord.Color.gold(),
    )
    await interaction.response.send_message(embed=embed, ephemeral=유저 is None)


@bot.tree.command(name="베팅", description="진행 중인 경기의 승자에게 가상 포인트를 겁니다.")
@app_commands.describe(선택="이길 것 같은 쪽 (A 또는 B)", 금액="거는 포인트 (1 이상, 잔액 이하)")
@app_commands.guild_only()
async def kb_bet(interaction: discord.Interaction, 선택: str, 금액: int) -> None:
    guild_id = interaction.guild_id or 0
    match = matches.get(interaction.channel_id or 0)
    if match is None or match.finished:
        await interaction.response.send_message("이 채널에는 진행 중인 경기가 없습니다.", ephemeral=True)
        return
    if not guild_id:
        await interaction.response.send_message("서버에서만 베팅할 수 있습니다.", ephemeral=True)
        return
    if interaction.user.id in match.participant_ids:
        await interaction.response.send_message("참가자는 베팅할 수 없습니다.", ephemeral=True)
        return
    if interaction.user.id in match.bets:
        await interaction.response.send_message(
            "이미 이 경기에 베팅했습니다. 한 경기에 한 번만 걸 수 있습니다.", ephemeral=True
        )
        return
    choice = 선택.strip().upper().replace("팀", "").strip()
    if choice not in ("A", "B"):
        await interaction.response.send_message("선택은 `A` 또는 `B`로 적어 주세요.", ephemeral=True)
        return
    if 금액 < 1:
        await interaction.response.send_message("금액은 1P 이상이어야 합니다.", ephemeral=True)
        return
    balance = storage().get_points(guild_id, interaction.user.id)
    if 금액 > balance:
        await interaction.response.send_message(f"잔액이 부족합니다. (현재 {balance}P)", ephemeral=True)
        return
    side = 0 if choice == "A" else 1
    storage().add_points(guild_id, interaction.user.id, -금액)
    match.bets[interaction.user.id] = (side, 금액)
    match.bet_names[interaction.user.id] = interaction.user.display_name
    _save_match_state(match)
    await interaction.response.send_message(
        f"🎲 **{_poll_label(match, side)}**에 **{금액}P**를 걸었습니다. (남은 포인트 {balance - 금액}P)",
        ephemeral=True,
    )


@bot.tree.command(name="토너먼트", description="참가 신청을 받아 싱글 토너먼트를 엽니다. (2~8명)")
@app_commands.describe(시간="경기 시간(분), 1~10. 비우면 칸타 기본 시간")
@app_commands.guild_only()
async def kb_tournament(interaction: discord.Interaction, 시간: int | None = None) -> None:
    channel, error = _match_channel(interaction)
    if error:
        await interaction.response.send_message(error, ephemeral=True)
        return
    if 시간 is not None and not 1 <= 시간 <= KANTA_MAX_MINUTES:
        await interaction.response.send_message(
            f"시간은 1분에서 {KANTA_MAX_MINUTES}분 사이로 정해 주세요.", ephemeral=True
        )
        return
    minutes = 시간 if 시간 is not None else storage().get_settings(interaction.guild_id or 0).kanta_minutes
    t = Tournament(channel=channel, host=interaction.user, minutes=minutes)
    view = TournamentView(t)
    tournaments[channel.id] = t
    await interaction.response.send_message(embed=_tournament_embed(t), view=view)
    message = await interaction.original_response()
    t.message = message  # type: ignore[assignment]


@bot.tree.command(name="예약", description="정해진 시각(KST)에 키배 도전장을 보내도록 예약합니다.")
@app_commands.describe(
    상대="맞붙을 상대",
    시간="도전장을 보낼 시각 (KST, HH:MM. 이미 지났으면 내일)",
    주제="키배 주제 (선택, '랜덤'이면 무작위)",
)
@app_commands.guild_only()
async def kb_reserve(
    interaction: discord.Interaction,
    상대: discord.Member,
    시간: str,
    주제: str | None = None,
) -> None:
    if 상대.bot:
        await interaction.response.send_message("봇과는 키배할 수 없습니다.", ephemeral=True)
        return
    if 상대.id == interaction.user.id:
        await interaction.response.send_message("자기 자신과는 키배할 수 없습니다.", ephemeral=True)
        return
    channel = interaction.channel
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        await interaction.response.send_message(
            "텍스트 채널이나 스레드에서만 예약할 수 있습니다.", ephemeral=True
        )
        return
    at = _parse_reserved_time(시간)
    if at is None:
        await interaction.response.send_message(
            "시간은 `21:30`처럼 시각:분(HH:MM, 24시간, KST)으로 적어 주세요.", ephemeral=True
        )
        return
    guild_id = interaction.guild_id or 0
    existing = storage().list_reservations(guild_id=guild_id, channel_id=channel.id)
    if len(existing) >= 20:
        await interaction.response.send_message(
            "이 채널의 예약은 20개까지 둘 수 있습니다.", ephemeral=True
        )
        return
    topic = _resolve_topic(주제) or ""
    reservation_id = storage().add_reservation(
        guild_id,
        channel.id,
        interaction.user.id,
        interaction.user.display_name,
        상대.id,
        상대.display_name,
        topic,
        at,
    )
    _schedule_reservation(reservation_id)
    when = datetime.fromtimestamp(at, KST).strftime("%m월 %d일 %H:%M")
    await interaction.response.send_message(
        f"⏰ 예약 #{reservation_id}을 잡았습니다. {when} (KST)에 {상대.mention}에게 도전장을 보냅니다.",
        ephemeral=True,
    )


@bot.tree.command(name="예약목록", description="이 채널의 예약 도전장을 보여 줍니다.")
@app_commands.guild_only()
async def kb_reserve_list(interaction: discord.Interaction) -> None:
    guild_id = interaction.guild_id or 0
    rows = storage().list_reservations(guild_id=guild_id, channel_id=interaction.channel_id or 0)
    if not rows:
        await interaction.response.send_message("이 채널에는 예약 도전장이 없습니다.", ephemeral=True)
        return
    lines: list[str] = []
    for reservation in rows:
        topic = _shorten(reservation.topic, 40) if reservation.topic else "자유 주제"
        lines.append(
            f"`#{reservation.id}` <t:{int(reservation.at)}:f> — "
            f"{_shorten(reservation.challenger_name, 20)} → {_shorten(reservation.opponent_name, 20)} · 주제: {topic}"
        )
    embed = discord.Embed(
        title="⏰ 예약 도전장 목록",
        description="\n".join(lines[:20]),
        color=discord.Color.blurple(),
    )
    embed.set_footer(text="취소하려면 /예약취소 번호:<번호>")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="예약취소", description="예약 도전장을 취소합니다.")
@app_commands.describe(번호="취소할 예약 번호 (/예약목록에서 확인)")
@app_commands.guild_only()
async def kb_reserve_cancel(interaction: discord.Interaction, 번호: int) -> None:
    reservation = storage().get_reservation(번호)
    guild_id = interaction.guild_id or 0
    if reservation is None or reservation.guild_id != guild_id:
        await interaction.response.send_message("해당 번호의 예약이 없습니다.", ephemeral=True)
        return
    permissions = getattr(interaction.user, "guild_permissions", None)
    is_admin = bool(permissions and permissions.manage_guild)
    if interaction.user.id != reservation.challenger_id and not is_admin:
        await interaction.response.send_message(
            "예약한 사람이나 관리자만 취소할 수 있습니다.", ephemeral=True
        )
        return
    storage().delete_reservation(번호)
    task = _reservation_tasks.get(번호)
    if task is not None and not task.done():
        task.cancel()
    await interaction.response.send_message(f"🛑 예약 #{번호}을 취소했습니다.")


async def _force_end_match(match: Match, reason: str | None = None) -> None:
    """관리자가 진행 중인 경기를 판정 없이 강제로 끝낸다."""
    if match.finished:
        return
    _finish(match)
    refund = _refund_bets(match)
    label = _KIND_LABELS.get(match.kind, "키배")
    text = f"🛑 관리자가 {label}를 강제 종료했습니다."
    if reason:
        text += f" (사유: {_shorten(reason, 100)})"
    if refund:
        text += f"\n{refund}"
    try:
        await _send_message(match, text, fallback=match.fallback)
        if match.kind in TIMED_KINDS and match.panel is not None:
            await match.panel.edit(embed=_kanta_cancelled_embed(match))
    except Exception:
        traceback.print_exc()


@bot.tree.command(name="키배강제종료", description="진행 중인 경기·도전장·토너먼트를 강제로 끝냅니다. (관리자 전용)")
@app_commands.describe(사유="종료 사유 (선택)", 유저="이 유저를 경기에서 뺄 때만 지정 (선택)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def kb_force_end(
    interaction: discord.Interaction,
    사유: str | None = None,
    유저: discord.Member | None = None,
) -> None:
    permissions = getattr(interaction.user, "guild_permissions", None)
    if permissions is None or not permissions.manage_guild:
        await interaction.response.send_message("서버 관리자만 쓸 수 있습니다.", ephemeral=True)
        return
    cid = interaction.channel_id or 0
    match = matches.get(cid)
    if 유저 is not None:
        if match is None:
            await interaction.response.send_message("이 채널에는 진행 중인 경기가 없습니다.", ephemeral=True)
            return
        if 유저.id not in match.participant_ids:
            await interaction.response.send_message("그 유저는 이 경기의 참가자가 아닙니다.", ephemeral=True)
            return
        side = 0 if 유저.id in {p.id for p in match.teams[0]} else 1
        remaining = tuple(player for player in match.teams[side] if player.id != 유저.id)
        if not remaining:
            await _force_end_match(match, 사유)
            await interaction.response.send_message(
                f"🛑 **{_shorten(유저.display_name, 30)}**님을 경기에서 빼면서 경기를 종료했습니다."
            )
            return
        teams = [match.teams[0], match.teams[1]]
        teams[side] = remaining
        match.teams = (teams[0], teams[1])
        _save_match_state(match)
        await interaction.response.send_message(
            f"🛑 **{_shorten(유저.display_name, 30)}**님을 경기에서 뺐습니다."
        )
        return
    if match is not None:
        await _force_end_match(match, 사유)
        await interaction.response.send_message("🛑 경기를 강제 종료했습니다.")
        return
    challenge = challenges.get(cid)
    if challenge is not None:
        challenge.resolved = True
        challenges.pop(cid, None)
        if challenge.message is not None:
            try:
                await challenge.message.edit(embed=_cancelled_challenge_embed(), view=None)
            except discord.HTTPException:
                pass
        await interaction.response.send_message("🛑 도전장을 강제로 취소했습니다.")
        return
    tournament = tournaments.get(cid)
    if tournament is not None:
        _cancel_tournament(tournament)
        try:
            if tournament.message is not None:
                await tournament.message.edit(embed=_tournament_cancelled_embed(), view=None)
        except discord.HTTPException:
            pass
        await interaction.response.send_message("🛑 토너먼트를 강제로 취소했습니다.")
        return
    await interaction.response.send_message("이 채널에는 진행 중인 경기나 도전장이 없습니다.", ephemeral=True)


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
        "⚡ 속도전",
        "`/속도전 상대 [주제]` — 60초 동안 한 사람당 발언 1개만(300자 제한) 기록하고 자동 판정합니다. 기본 키배 기준으로 매깁니다.",
    ),
    (
        "👥 팀전",
        "`/팀전 상대1 [상대2] [상대3] [팀원1] [팀원2] [주제]` — 팀을 나눠 바로 시작합니다. (최대 3:3)",
    ),
    (
        "🏳️ 판결 · 기권 · 취소 · 현황",
        "`/판결` — 키배를 끝내고 판정합니다.\n"
        "`/기권` — 참가자가 기권하면 상대 승리로 바로 판정합니다.\n"
        "`/키배취소` — 참가자가 진행 중인 경기·도전장·토너먼트를 취소합니다.\n"
        "`/현황` — 남은 시간, 발언 수, 현재 점수를 보여 줍니다.",
    ),
    (
        "🎮 놀이",
        "`/주제` — 랜덤 주제 하나 (도전장 주제에 `랜덤`을 넣어도 무작위 주제)\n"
        "`/포인트 [유저]` — 가상 포인트 잔액\n"
        "`/베팅 선택:A 금액:100` — 진행 중인 경기 승자에 베팅 (맞히면 2배, 무승부·취소는 환불)\n"
        "`/토너먼트 [시간]` — 참가 신청을 받아 2~8명 싱글 토너먼트 개최\n"
        "`/예약 상대 시간 [주제]` — KST HH:MM에 도전장을 보내도록 예약 (시간: `21:30`)\n"
        "`/예약목록`, `/예약취소 번호` — 예약 확인·취소",
    ),
    (
        "📊 기록",
        "`/전적 [유저]` — 승패·승률·연승·업적·발언 타입 통계\n"
        "`/랭킹 [이번달]` — 서버 랭킹 TOP 10 (전체 또는 이번 달)\n"
        "`/기보 [번호]` — 최근 판결 기록 5판, 번호를 넣으면 한 판 상세\n"
        "`/진단` — 봇이 이 채널을 읽고 보낼 수 있는지 확인",
    ),
    (
        "⚙️ 설정 (관리자)",
        "`/설정` — 기록 채널, 칸타·장애타·근성타 시간, 키배 제한 시간, 금지어, 욕설 감점, 관전자 예측 점수, 알림 역할, "
        "AI 키·모델·말투를 바꿉니다.\n"
        "`/키배강제종료 [사유] [유저]` — 경기·도전장·토너먼트를 강제로 끝내거나 참가자를 뺍니다.\n"
        "`/시즌초기화` — 이번 달 시즌 랭킹 기록을 지웁니다.\n"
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
    투표점수="관전자 예측 표 차이 1표당 반영 점수(0~10, 0이면 끔)",
    AI말투="AI 심판 말투 (진지, 해설가, 냉정. '없음'이면 기본)",
    알림역할="경기가 시작될 때 멘션할 역할",
    알림끄기="알림 역할 멘션을 끕니다",
    AI키="AI 심판에 쓸 API 키. Gemini(AIza...), OpenRouter(sk-or-...), NVIDIA(nvapi-...) 키. '없음'이면 지웁니다",
    AI모델="AI 모델 이름 (선택). '없음'이면 기본 모델로 되돌립니다",
)
@app_commands.rename(AI키="ai키", AI모델="ai모델", AI말투="ai말투")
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
    투표점수: int | None = None,
    AI말투: str | None = None,
    알림역할: discord.Role | None = None,
    알림끄기: bool = False,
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
    if 투표점수 is not None:
        if not 0 <= 투표점수 <= 10:
            await interaction.response.send_message(
                "관전자 예측 점수는 0에서 10 사이로 정해 주세요. (0이면 끄기)", ephemeral=True
            )
            return
        settings.vote_bonus = 투표점수
        changed.append(
            "관전자 예측 점수 → 끔"
            if 투표점수 == 0
            else f"관전자 예측 점수 → 표 차이 1표당 {투표점수}점"
        )
    if AI말투 is not None:
        tone_text = AI말투.strip()
        if tone_text in ("", "없음", "기본"):
            settings.ai_tone = ""
            changed.append("AI 말투 → 기본 (진지)")
        elif tone_text not in TONE_CHOICES:
            await interaction.response.send_message(
                "AI 말투는 진지, 해설가, 냉정 중 하나로 정해 주세요. (또는 '없음')", ephemeral=True
            )
            return
        else:
            settings.ai_tone = tone_text
            changed.append(f"AI 말투 → {tone_text}")
    if 알림역할 is not None:
        settings.notify_role_id = 알림역할.id
        changed.append(f"알림 역할 → {알림역할.mention}")
    if 알림끄기:
        settings.notify_role_id = None
        changed.append("알림 역할 끄기")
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
    await _restore_state()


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

    if match.kind == "speed":
        if match.entries.get(message.author.id):
            return  # 속도전은 한 사람당 첫 발언 1개만 기록한다
        if len(content) > SPEED_CHAR_LIMIT:
            content = content[: SPEED_CHAR_LIMIT - 1].rstrip() + "…"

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
    _save_match_state(match)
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
