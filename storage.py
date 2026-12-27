"""전적·설정 저장소 (SQLite). 봇을 재시작해도 기록이 남는다."""
from __future__ import annotations

import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DB_PATH = "keybae.db"
DEFAULT_POINTS = 1000  # 가상 포인트 첫 지급액


def current_season(ts: float | None = None) -> str:
    """시즌 이름 (KST 기준 연-월)."""
    return time.strftime("%Y-%m", time.localtime(ts if ts is not None else time.time()))


@dataclass
class GuildSettings:
    record_channel_id: int | None = None
    kanta_minutes: int = 3
    jangae_minutes: int = 3
    geunseong_minutes: int = 3
    profanity_penalty: float = 3.0
    banned_words: tuple[str, ...] = ()
    ai_api_key: str = ""  # /설정에서 넣은 서버 전용 AI 키 (없으면 환경 변수 설정 사용)
    ai_provider: str = ""  # "gemini" | "openrouter" | "nvidia"
    ai_model: str = ""  # 비우면 제공자 기본 모델
    match_minutes: int = 0  # 키배 제한 시간(분). 0이면 환경 변수 기본값을 쓴다
    vote_bonus: int = 0  # 관전자 예측 표 차이 1표당 반영 점수 (0이면 반영 안 함)
    ai_tone: str = ""  # AI 심판 말투 ("진지" | "해설가" | "냉정", 비우면 기본)
    notify_role_id: int | None = None  # 경기 시작 때 알릴 역할


@dataclass
class MatchRecord:
    """판결 기록 한 줄 (/기보에 보여 준다)."""

    recorded_at: float
    kind: str  # "keybae" | "kanta" | "jangae" | "geunseong" | "speed" | "team"
    mode: str  # "rules" | "ai"
    topic: str
    team_a: str
    team_b: str
    winner: str  # "a" | "b" | "tie"
    score_a: float = 0.0
    score_b: float = 0.0
    margin: float = 0.0
    record_id: int = 0  # history 표 id (/기보 번호 조회용)
    detail: str = ""  # 상세 보기용 JSON 문자열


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
    current_streak: int = 0
    best_streak: int = 0

    @property
    def win_rate(self) -> float:
        return (self.wins / self.rounds * 100) if self.rounds else 0.0

    @property
    def avg_score(self) -> float:
        return (self.total_score / self.rounds) if self.rounds else 0.0


@dataclass
class Reservation:
    """예약 도전장 한 건."""

    id: int
    guild_id: int
    channel_id: int
    challenger_id: int
    challenger_name: str
    opponent_id: int
    opponent_name: str
    topic: str
    at: float  # 도전장을 보낼 시각 (unix time)
    created_at: float = 0.0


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
                match_minutes INTEGER NOT NULL DEFAULT 0,
                vote_bonus INTEGER NOT NULL DEFAULT 0,
                ai_tone TEXT NOT NULL DEFAULT '',
                notify_role_id INTEGER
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
                margin REAL NOT NULL DEFAULT 0,
                detail TEXT NOT NULL DEFAULT ''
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
                current_streak INTEGER NOT NULL DEFAULT 0,
                best_streak INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS season_stats (
                guild_id INTEGER NOT NULL,
                season TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                wins INTEGER NOT NULL DEFAULT 0,
                losses INTEGER NOT NULL DEFAULT 0,
                ties INTEGER NOT NULL DEFAULT 0,
                rounds INTEGER NOT NULL DEFAULT 0,
                total_score REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, season, user_id)
            );
            CREATE TABLE IF NOT EXISTS points (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                balance INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS active_matches (
                channel_id INTEGER PRIMARY KEY,
                data TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS verdicts (
                message_id INTEGER PRIMARY KEY,
                channel_id INTEGER NOT NULL,
                data TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS reservations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                challenger_id INTEGER NOT NULL,
                challenger_name TEXT NOT NULL DEFAULT '',
                opponent_id INTEGER NOT NULL,
                opponent_name TEXT NOT NULL DEFAULT '',
                topic TEXT NOT NULL DEFAULT '',
                at REAL NOT NULL,
                created_at REAL NOT NULL DEFAULT 0
            );
            """
        )
        # 예전 DB에는 새 칸이 없으므로 없으면 붙인다.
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
        if "vote_bonus" not in columns:
            self.conn.execute(
                "ALTER TABLE settings ADD COLUMN vote_bonus INTEGER NOT NULL DEFAULT 0"
            )
        if "ai_tone" not in columns:
            self.conn.execute(
                "ALTER TABLE settings ADD COLUMN ai_tone TEXT NOT NULL DEFAULT ''"
            )
        if "notify_role_id" not in columns:
            self.conn.execute("ALTER TABLE settings ADD COLUMN notify_role_id INTEGER")

        history_columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(history)")}
        if "detail" not in history_columns:
            self.conn.execute("ALTER TABLE history ADD COLUMN detail TEXT NOT NULL DEFAULT ''")

        stats_columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(stats)")}
        for column in ("kanta", "jangae", "neutral", "current_streak", "best_streak"):
            if column not in stats_columns:
                self.conn.execute(
                    f"ALTER TABLE stats ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0"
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
            vote_bonus=int(row["vote_bonus"]),
            ai_tone=str(row["ai_tone"]),
            notify_role_id=row["notify_role_id"],
        )

    def save_settings(self, guild_id: int, settings: GuildSettings) -> None:
        self.conn.execute(
            """
            INSERT INTO settings
                (guild_id, record_channel_id, kanta_minutes, jangae_minutes, geunseong_minutes,
                 profanity_penalty, banned_words, ai_api_key, ai_provider, ai_model, match_minutes,
                 vote_bonus, ai_tone, notify_role_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                match_minutes = excluded.match_minutes,
                vote_bonus = excluded.vote_bonus,
                ai_tone = excluded.ai_tone,
                notify_role_id = excluded.notify_role_id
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
                settings.vote_bonus,
                settings.ai_tone,
                settings.notify_role_id,
            ),
        )
        self.conn.commit()

    # ---------------------------------------------------------------- 전적
    def record_results(
        self, guild_id: int, results: list[PlayerResult], ts: float | None = None
    ) -> None:
        season = current_season(ts)
        for item in results:
            won = 1 if item.result == "win" else 0
            lost = 1 if item.result == "loss" else 0
            tie = 1 if item.result == "tie" else 0
            self.conn.execute(
                """
                INSERT INTO stats
                    (guild_id, user_id, wins, losses, ties, rounds, total_score, kanta, jangae,
                     neutral, current_streak, best_streak)
                VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET
                    wins = stats.wins + excluded.wins,
                    losses = stats.losses + excluded.losses,
                    ties = stats.ties + excluded.ties,
                    rounds = stats.rounds + 1,
                    total_score = stats.total_score + excluded.total_score,
                    kanta = stats.kanta + excluded.kanta,
                    jangae = stats.jangae + excluded.jangae,
                    neutral = stats.neutral + excluded.neutral,
                    current_streak = CASE
                        WHEN excluded.wins = 1 THEN stats.current_streak + 1
                        WHEN excluded.losses = 1 THEN 0
                        ELSE stats.current_streak
                    END,
                    best_streak = MAX(
                        stats.best_streak,
                        CASE
                            WHEN excluded.wins = 1 THEN stats.current_streak + 1
                            ELSE stats.best_streak
                        END
                    )
                """,
                (
                    guild_id,
                    item.user_id,
                    won,
                    lost,
                    tie,
                    round(item.score, 1),
                    item.kanta,
                    item.jangae,
                    item.neutral,
                    won,
                    won,
                ),
            )
            self.conn.execute(
                """
                INSERT INTO season_stats
                    (guild_id, season, user_id, wins, losses, ties, rounds, total_score)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(guild_id, season, user_id) DO UPDATE SET
                    wins = season_stats.wins + excluded.wins,
                    losses = season_stats.losses + excluded.losses,
                    ties = season_stats.ties + excluded.ties,
                    rounds = season_stats.rounds + 1,
                    total_score = season_stats.total_score + excluded.total_score
                """,
                (
                    guild_id,
                    season,
                    item.user_id,
                    won,
                    lost,
                    tie,
                    round(item.score, 1),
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
            current_streak=row["current_streak"],
            best_streak=row["best_streak"],
        )

    def get_user_stats(self, guild_id: int, user_id: int) -> UserStats | None:
        row = self.conn.execute(
            "SELECT * FROM stats WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()
        return self._row_to_stats(row) if row is not None else None

    # ---------------------------------------------------------------- 기보
    def record_history(self, guild_id: int, record: MatchRecord) -> int:
        cursor = self.conn.execute(
            """
            INSERT INTO history
                (guild_id, recorded_at, kind, mode, topic, team_a, team_b, winner,
                 score_a, score_b, margin, detail)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                record.detail,
            ),
        )
        self.conn.commit()
        return int(cursor.lastrowid or 0)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> MatchRecord:
        return MatchRecord(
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
            record_id=int(row["id"]),
            detail=str(row["detail"]),
        )

    def recent_history(self, guild_id: int, limit: int = 5) -> list[MatchRecord]:
        rows = self.conn.execute(
            "SELECT * FROM history WHERE guild_id = ? ORDER BY id DESC LIMIT ?",
            (guild_id, limit),
        ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def history_by_id(self, guild_id: int, record_id: int) -> MatchRecord | None:
        row = self.conn.execute(
            "SELECT * FROM history WHERE guild_id = ? AND id = ?",
            (guild_id, record_id),
        ).fetchone()
        return self._row_to_record(row) if row is not None else None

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

    # ---------------------------------------------------------------- 시즌 랭킹
    def top_season_stats(
        self, guild_id: int, season: str, limit: int = 10
    ) -> list[tuple[int, UserStats]]:
        rows = self.conn.execute(
            """
            SELECT * FROM season_stats WHERE guild_id = ? AND season = ?
            ORDER BY wins DESC, losses ASC, total_score DESC, rounds DESC
            LIMIT ?
            """,
            (guild_id, season, limit),
        ).fetchall()
        return [
            (
                row["user_id"],
                UserStats(
                    wins=row["wins"],
                    losses=row["losses"],
                    ties=row["ties"],
                    rounds=row["rounds"],
                    total_score=float(row["total_score"]),
                ),
            )
            for row in rows
        ]

    def reset_season(self, guild_id: int, season: str) -> int:
        cursor = self.conn.execute(
            "DELETE FROM season_stats WHERE guild_id = ? AND season = ?",
            (guild_id, season),
        )
        self.conn.commit()
        return int(cursor.rowcount or 0)

    # ---------------------------------------------------------------- 포인트
    def get_points(self, guild_id: int, user_id: int) -> int:
        row = self.conn.execute(
            "SELECT balance FROM points WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()
        return int(row["balance"]) if row is not None else DEFAULT_POINTS

    def add_points(self, guild_id: int, user_id: int, delta: int) -> int:
        balance = max(0, self.get_points(guild_id, user_id) + int(delta))
        self.conn.execute(
            """
            INSERT INTO points (guild_id, user_id, balance) VALUES (?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET balance = excluded.balance
            """,
            (guild_id, user_id, balance),
        )
        self.conn.commit()
        return balance

    # ---------------------------------------------------------------- 진행 상태
    def save_active_match(self, channel_id: int, data: str) -> None:
        self.conn.execute(
            """
            INSERT INTO active_matches (channel_id, data) VALUES (?, ?)
            ON CONFLICT(channel_id) DO UPDATE SET data = excluded.data
            """,
            (channel_id, data),
        )
        self.conn.commit()

    def delete_active_match(self, channel_id: int) -> None:
        self.conn.execute("DELETE FROM active_matches WHERE channel_id = ?", (channel_id,))
        self.conn.commit()

    def all_active_matches(self) -> list[tuple[int, str]]:
        rows = self.conn.execute("SELECT channel_id, data FROM active_matches").fetchall()
        return [(row["channel_id"], row["data"]) for row in rows]

    def save_verdict(self, message_id: int, channel_id: int, data: str) -> None:
        self.conn.execute(
            """
            INSERT INTO verdicts (message_id, channel_id, data) VALUES (?, ?, ?)
            ON CONFLICT(message_id) DO UPDATE SET data = excluded.data, channel_id = excluded.channel_id
            """,
            (message_id, channel_id, data),
        )
        self.conn.commit()

    def delete_verdict(self, message_id: int) -> None:
        self.conn.execute("DELETE FROM verdicts WHERE message_id = ?", (message_id,))
        self.conn.commit()

    def all_verdicts(self) -> list[tuple[int, int, str]]:
        rows = self.conn.execute("SELECT message_id, channel_id, data FROM verdicts").fetchall()
        return [(row["message_id"], row["channel_id"], row["data"]) for row in rows]

    # ---------------------------------------------------------------- 예약
    def add_reservation(
        self,
        guild_id: int,
        channel_id: int,
        challenger_id: int,
        challenger_name: str,
        opponent_id: int,
        opponent_name: str,
        topic: str,
        at: float,
    ) -> int:
        cursor = self.conn.execute(
            """
            INSERT INTO reservations
                (guild_id, channel_id, challenger_id, challenger_name, opponent_id,
                 opponent_name, topic, at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                guild_id,
                channel_id,
                challenger_id,
                challenger_name,
                opponent_id,
                opponent_name,
                topic,
                at,
                time.time(),
            ),
        )
        self.conn.commit()
        return int(cursor.lastrowid or 0)

    @staticmethod
    def _row_to_reservation(row: sqlite3.Row) -> Reservation:
        return Reservation(
            id=int(row["id"]),
            guild_id=int(row["guild_id"]),
            channel_id=int(row["channel_id"]),
            challenger_id=int(row["challenger_id"]),
            challenger_name=str(row["challenger_name"]),
            opponent_id=int(row["opponent_id"]),
            opponent_name=str(row["opponent_name"]),
            topic=str(row["topic"]),
            at=float(row["at"]),
            created_at=float(row["created_at"]),
        )

    def get_reservation(self, reservation_id: int) -> Reservation | None:
        row = self.conn.execute(
            "SELECT * FROM reservations WHERE id = ?", (reservation_id,)
        ).fetchone()
        return self._row_to_reservation(row) if row is not None else None

    def list_reservations(
        self, guild_id: int | None = None, channel_id: int | None = None
    ) -> list[Reservation]:
        query = "SELECT * FROM reservations"
        clauses: list[str] = []
        params: list[int] = []
        if guild_id is not None:
            clauses.append("guild_id = ?")
            params.append(guild_id)
        if channel_id is not None:
            clauses.append("channel_id = ?")
            params.append(channel_id)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY at ASC, id ASC"
        rows = self.conn.execute(query, params).fetchall()
        return [self._row_to_reservation(row) for row in rows]

    def delete_reservation(self, reservation_id: int) -> bool:
        cursor = self.conn.execute("DELETE FROM reservations WHERE id = ?", (reservation_id,))
        self.conn.commit()
        return bool(cursor.rowcount)
