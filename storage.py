"""전적·설정 저장소 (SQLite). 봇을 재시작해도 기록이 남는다."""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DB_PATH = "keybae.db"


@dataclass
class GuildSettings:
    record_channel_id: int | None = None
    kanta_minutes: int = 3
    jangae_minutes: int = 3
    geunseong_minutes: int = 3
    profanity_penalty: float = 3.0
    banned_words: tuple[str, ...] = ()
    ai_api_key: str = ""  # /설정에서 넣은 서버 전용 AI 키 (없으면 환경 변수 설정 사용)
    ai_provider: str = ""  # "gemini" | "openrouter"
    ai_model: str = ""  # 비우면 제공자 기본 모델
    match_minutes: int = 0  # 키배 제한 시간(분). 0이면 환경 변수 기본값을 쓴다


@dataclass
class MatchRecord:
    """판결 기록 한 줄 (/기보에 보여 준다)."""

    recorded_at: float
    kind: str  # "keybae" | "kanta" | "jangae" | "geunseong" | "team"
    mode: str  # "rules" | "ai"
    topic: str
    team_a: str
    team_b: str
    winner: str  # "a" | "b" | "tie"
    score_a: float = 0.0
    score_b: float = 0.0
    margin: float = 0.0


@dataclass
class PlayerResult:
    user_id: int
    result: str  # "win" | "loss" | "tie"
    score: float
    kanta: int = 0
    jangae: int = 0
    neutral: int = 0


@dataclass
class UserStats:
    wins: int = 0
    losses: int = 0
    ties: int = 0
    rounds: int = 0
    total_score: float = 0.0
    kanta: int = 0
    jangae: int = 0
    neutral: int = 0

    @property
    def win_rate(self) -> float:
        return (self.wins / self.rounds * 100) if self.rounds else 0.0

    @property
    def avg_score(self) -> float:
        return (self.total_score / self.rounds) if self.rounds else 0.0


class Storage:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.getenv("DB_PATH", "").strip() or DEFAULT_DB_PATH
        if self.path != ":memory:":
            parent = Path(self.path).parent
            if str(parent) not in ("", "."):
                parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self._init()

    def _init(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                guild_id INTEGER PRIMARY KEY,
                record_channel_id INTEGER,
                kanta_minutes INTEGER NOT NULL DEFAULT 3,
                jangae_minutes INTEGER NOT NULL DEFAULT 3,
                geunseong_minutes INTEGER NOT NULL DEFAULT 3,
                profanity_penalty REAL NOT NULL DEFAULT 3.0,
                banned_words TEXT NOT NULL DEFAULT '',
                ai_api_key TEXT NOT NULL DEFAULT '',
                ai_provider TEXT NOT NULL DEFAULT '',
                ai_model TEXT NOT NULL DEFAULT '',
                match_minutes INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                recorded_at REAL NOT NULL,
                kind TEXT NOT NULL DEFAULT 'keybae',
                mode TEXT NOT NULL DEFAULT 'rules',
                topic TEXT NOT NULL DEFAULT '',
                team_a TEXT NOT NULL DEFAULT '',
                team_b TEXT NOT NULL DEFAULT '',
                winner TEXT NOT NULL DEFAULT 'tie',
                score_a REAL NOT NULL DEFAULT 0,
                score_b REAL NOT NULL DEFAULT 0,
                margin REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS stats (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                wins INTEGER NOT NULL DEFAULT 0,
                losses INTEGER NOT NULL DEFAULT 0,
                ties INTEGER NOT NULL DEFAULT 0,
                rounds INTEGER NOT NULL DEFAULT 0,
                total_score REAL NOT NULL DEFAULT 0,
                kanta INTEGER NOT NULL DEFAULT 0,
                jangae INTEGER NOT NULL DEFAULT 0,
                neutral INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );
            """
        )
        # 예전 DB에는 AI 칸이 없으므로 없으면 붙인다.
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(settings)")}
        for column in ("ai_api_key", "ai_provider", "ai_model"):
            if column not in columns:
                self.conn.execute(
                    f"ALTER TABLE settings ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
                )
        if "match_minutes" not in columns:
            self.conn.execute(
                "ALTER TABLE settings ADD COLUMN match_minutes INTEGER NOT NULL DEFAULT 0"
            )
        if "jangae_minutes" not in columns:
            self.conn.execute(
                "ALTER TABLE settings ADD COLUMN jangae_minutes INTEGER NOT NULL DEFAULT 3"
            )
        if "geunseong_minutes" not in columns:
            self.conn.execute(
                "ALTER TABLE settings ADD COLUMN geunseong_minutes INTEGER NOT NULL DEFAULT 3"
            )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---------------------------------------------------------------- 설정
    def get_settings(self, guild_id: int) -> GuildSettings:
        row = self.conn.execute(
            "SELECT * FROM settings WHERE guild_id = ?", (guild_id,)
        ).fetchone()
        if row is None:
            return GuildSettings()
        banned = tuple(word for word in str(row["banned_words"]).split(",") if word)
        return GuildSettings(
            record_channel_id=row["record_channel_id"],
            kanta_minutes=int(row["kanta_minutes"]),
            jangae_minutes=int(row["jangae_minutes"]),
            geunseong_minutes=int(row["geunseong_minutes"]),
            profanity_penalty=float(row["profanity_penalty"]),
            banned_words=banned,
            ai_api_key=str(row["ai_api_key"]),
            ai_provider=str(row["ai_provider"]),
            ai_model=str(row["ai_model"]),
            match_minutes=int(row["match_minutes"]),
        )

    def save_settings(self, guild_id: int, settings: GuildSettings) -> None:
        self.conn.execute(
            """
                            INSERT INTO settings
                (guild_id, record_channel_id, kanta_minutes, jangae_minutes, geunseong_minutes, profanity_penalty,
                 banned_words, ai_api_key, ai_provider, ai_model, match_minutes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                record_channel_id = excluded.record_channel_id,
                kanta_minutes = excluded.kanta_minutes,
                jangae_minutes = excluded.jangae_minutes,
                geunseong_minutes = excluded.geunseong_minutes,
                profanity_penalty = excluded.profanity_penalty,
                banned_words = excluded.banned_words,
                ai_api_key = excluded.ai_api_key,
                ai_provider = excluded.ai_provider,
                ai_model = excluded.ai_model,
                match_minutes = excluded.match_minutes
            """,
            (
                guild_id,
                settings.record_channel_id,
                settings.kanta_minutes,
                settings.jangae_minutes,
                settings.geunseong_minutes,
                settings.profanity_penalty,
                ",".join(settings.banned_words),
                settings.ai_api_key,
                settings.ai_provider,
                settings.ai_model,
                settings.match_minutes,
            ),
        )
        self.conn.commit()

    # ---------------------------------------------------------------- 전적
    def record_results(self, guild_id: int, results: list[PlayerResult]) -> None:
        for item in results:
            self.conn.execute(
                """
                INSERT INTO stats
                    (guild_id, user_id, wins, losses, ties, rounds, total_score, kanta, jangae, neutral)
                VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET
                    wins = wins + excluded.wins,
                    losses = losses + excluded.losses,
                    ties = ties + excluded.ties,
                    rounds = rounds + 1,
                    total_score = total_score + excluded.total_score,
                    kanta = kanta + excluded.kanta,
                    jangae = jangae + excluded.jangae,
                    neutral = neutral + excluded.neutral
                """,
                (
                    guild_id,
                    item.user_id,
                    1 if item.result == "win" else 0,
                    1 if item.result == "loss" else 0,
                    1 if item.result == "tie" else 0,
                    round(item.score, 1),
                    item.kanta,
                    item.jangae,
                    item.neutral,
                ),
            )
        self.conn.commit()

    @staticmethod
    def _row_to_stats(row: sqlite3.Row) -> UserStats:
        return UserStats(
            wins=row["wins"],
            losses=row["losses"],
            ties=row["ties"],
            rounds=row["rounds"],
            total_score=float(row["total_score"]),
            kanta=row["kanta"],
            jangae=row["jangae"],
            neutral=row["neutral"],
        )

    def get_user_stats(self, guild_id: int, user_id: int) -> UserStats | None:
        row = self.conn.execute(
            "SELECT * FROM stats WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()
        return self._row_to_stats(row) if row is not None else None

    # ---------------------------------------------------------------- 기보
    def record_history(self, guild_id: int, record: MatchRecord) -> None:
        self.conn.execute(
            """
            INSERT INTO history
                (guild_id, recorded_at, kind, mode, topic, team_a, team_b, winner,
                 score_a, score_b, margin)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                guild_id,
                record.recorded_at,
                record.kind,
                record.mode,
                record.topic,
                record.team_a,
                record.team_b,
                record.winner,
                round(record.score_a, 1),
                round(record.score_b, 1),
                round(record.margin, 1),
            ),
        )
        self.conn.commit()

    def recent_history(self, guild_id: int, limit: int = 5) -> list[MatchRecord]:
        rows = self.conn.execute(
            "SELECT * FROM history WHERE guild_id = ? ORDER BY id DESC LIMIT ?",
            (guild_id, limit),
        ).fetchall()
        return [
            MatchRecord(
                recorded_at=float(row["recorded_at"]),
                kind=str(row["kind"]),
                mode=str(row["mode"]),
                topic=str(row["topic"]),
                team_a=str(row["team_a"]),
                team_b=str(row["team_b"]),
                winner=str(row["winner"]),
                score_a=float(row["score_a"]),
                score_b=float(row["score_b"]),
                margin=float(row["margin"]),
            )
            for row in rows
        ]

    def top_stats(self, guild_id: int, limit: int = 10) -> list[tuple[int, UserStats]]:
        rows = self.conn.execute(
            """
            SELECT * FROM stats WHERE guild_id = ?
            ORDER BY wins DESC, losses ASC, total_score DESC, rounds DESC
            LIMIT ?
            """,
            (guild_id, limit),
        ).fetchall()
        return [(row["user_id"], self._row_to_stats(row)) for row in rows]
