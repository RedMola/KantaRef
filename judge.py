"""키배(키보드 배틀) 판정 로직.

Discord와 분리된 순수 함수 모음이다. 양쪽 발언 목록을 넣으면 점수와 판정이 나온다.
점수는 규칙 기반이라 재미로만 보는 용도다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

CATEGORY_MAX: dict[str, int] = {
    "논리력": 25,
    "근거력": 25,
    "반박력": 20,
    "태도": 20,
    "성실도": 10,
}

# 장애타 전용 채점 항목: 욕설을 얼마나 잘하는지를 본다.
JANGAE_CATEGORY_MAX: dict[str, int] = {
    "욕설력": 40,
    "화력": 30,
    "독창성": 20,
    "성실도": 10,
}

# 근성타 전용 채점 항목: 정해진 시간 동안 마지막까지 버텼는지를 본다.
GEUNSEONG_CATEGORY_MAX: dict[str, int] = {
    "지속력": 40,
    "물량": 30,
    "꾸준함": 20,
    "성실도": 10,
}

# 논리 전개를 보여 주는 연결어와 구조 표시
LOGIC_WORDS = (
    "그래서", "따라서", "그러므로", "그러니", "왜냐하면", "때문", "이유는", "근거는",
    "반면", "하지만", "그런데", "그렇다면", "만약", "예를 들어", "예시", "첫째", "둘째",
    "셋째", "우선", "결국", "정리하면", "요약하면", "오히려", "게다가", "거기에",
    "논리적으로", "생각해 보면", "비교하면", "결론", "핵심은", "문제는", "중요한 건",
)

# 상대 주장을 받아치는 표현
REBUTTAL_WORDS = (
    "하지만", "그렇지만", "그건", "그게", "네 말은", "니 말은", "너 말은", "그 주장",
    "그 말은", "말이 안", "않다", "아니다", "아닌데", "아니라", "그렇지 않", "반대로",
    "오히려", "어째서", "무슨 소리", "뭔 소리", "그렇게 따지면", "근거가 없", "증명",
    "반박", "틀렸", "잘못",
)

# 근거로 볼 수 있는 출처 표현
CITATION_WORDS = (
    "출처", "자료", "통계", "연구", "논문", "기사", "뉴스", "보고서", "발표에 따르면",
    "조사", "설문", "전문가", "판례", "법률", "헌법", "규정", "공식 문서", "레퍼런스",
)

# 태도 점수를 크게 깎는 욕설
PROFANITY = (
    "시발", "씨발", "ㅅㅂ", "ㅆㅂ", "병신", "븅신", "ㅄ", "지랄", "염병", "꺼져", "닥쳐",
    "개소리", "헛소리", "미친", "정신 나갔", "뇌가 없", "찐따", "급식충", "틀딱", "한심",
    "멍청", "바보", "등신", "개같",
)

# 태도 점수를 조금 깎는 비하·조롱 표현
MOCKING = (
    "니가 뭔데", "너나 잘", "수준", "어쩌라고", "그래서 뭐", "초딩", "국평오", "알바",
    "웃기고 있네", "웃긴다", "말도 안 되는 소리", "코미디", "쇼 하네",
)

URL_RE = re.compile(r"https?://\S+")
LIST_RE = re.compile(r"(?m)^\s*\d+[.)]\s*")
STRUCTURE_RE = re.compile(r"(?m)^\s*(?:\d+[.)]|[①-⑤]|[-•*])\s*")
SENTENCE_RE = re.compile(r"[.?!。？！\n]+")
NUMBER_RE = re.compile(
    r"\d+(?:[.,]\d+)?\s*"
    r"(?:%|퍼센트|원|명|개|년|개월|월|일|회|번|배|위|조|억|만|천|시간|분|초|km|kg|cm|도|층|권|쪽|페이지)?"
)
LAUGH_RE = re.compile(r"[ㅋㅎ]{3,}")

# 칸타에서 금지하는 과거 언급 표현 (과거배제)
PAST_WORDS = (
    "아까", "지난번", "지난 번", "지난판", "지난 판", "지난 경기", "지난 게임",
    "저번", "예전", "과거", "그때", "옛날", "전판", "전 판", "어제",
    "그 전에", "전에 했", "전에 말했", "전에 말한", "하던 말", "직전 판", "앞판",
)

# 발언별 타입 판독
STYLE_KANTA = "kanta"  # 칸타(논리타)
STYLE_JANGAE = "jangae"  # 장애타
STYLE_MIXED = "mixed"


@dataclass(frozen=True)
class JudgeRules:
    """서버별·경기별 판정 규칙. 기본값은 코드에 박힌 목록 그대로다."""

    banned_words: tuple[str, ...] = ()
    profanity_penalty: float = 3.0  # 욕설·금지어 1회당 태도 감점
    allow_profanity: bool = False  # 칸타·장애타: 욕설은 허용이라 감점하지 않는다
    forbid_past: bool = False  # 칸타: 과거 언급 금지 (과거배제). 어기면 실격
    jangae: bool = False  # 장애타: 욕설 실력(욕설력·화력·독창성·성실도)으로 채점
    geunseong: bool = False  # 근성타: 마지막까지 버틴 정도(지속력·물량·꾸준함·성실도)로 채점
    window_start: float = 0.0  # 근성타 진행 시작 시각 (지속력·꾸준함 계산용)
    window_end: float = 0.0  # 근성타 마감 시각


DEFAULT_RULES = JudgeRules()


@dataclass
class Entry:
    """한 명이 남긴 발언 하나."""

    content: str
    attachments: int = 0
    replied_to_opponent: bool = False
    at: float = 0.0  # 발언 시각 (여러 명 발언을 시간순으로 합칠 때 쓴다)


@dataclass
class StyleReport:
    """발언별 타입 판독 결과."""

    kanta: int = 0  # 칸타(논리타)로 분류된 발언 수
    jangae: int = 0  # 장애타로 분류된 발언 수
    neutral: int = 0  # 중립(판독 불가·도배) 발언 수
    dominant: str | None = None  # STYLE_KANTA | STYLE_JANGAE | STYLE_MIXED | None
    dominant_percent: int = 0
    kanta_line: str | None = None
    jangae_line: str | None = None


@dataclass
class SideScore:
    categories: dict[str, float]
    total: float
    message_count: int
    char_count: int
    best_line: str | None
    notes: list[str] = field(default_factory=list)
    style: StyleReport = field(default_factory=StyleReport)
    disqualified: bool = False  # 과거 언급 금지 위반으로 실격


@dataclass
class Verdict:
    winner: Literal["a", "b", "tie"]
    a: SideScore
    b: SideScore
    margin: float
    summary: str


def _empty_score() -> SideScore:
    return SideScore(
        categories={name: 0.0 for name in CATEGORY_MAX},
        total=0.0,
        message_count=0,
        char_count=0,
        best_line=None,
    )


def _banned_hits(text: str, rules: JudgeRules) -> int:
    if not rules.banned_words:
        return 0
    low = text.lower()
    return sum(low.count(word.lower()) for word in rules.banned_words if word)


def _raw_attack_hits(text: str, rules: JudgeRules) -> int:
    """욕설과 서버 금지어를 합친 횟수. (타입 판독용)"""
    return sum(text.count(word) for word in PROFANITY) + _banned_hits(text, rules)


def _attack_word_hits(text: str, rules: JudgeRules) -> int:
    """태도 감점 대상이 되는 욕설·금지어 횟수. 칸타처럼 욕설이 허용되면 욕설은 세지 않는다."""
    hits = _banned_hits(text, rules)
    if not rules.allow_profanity:
        hits += sum(text.count(word) for word in PROFANITY)
    return hits


def past_hits(text: str) -> int:
    """과거 언급 표현 횟수. (칸타 과거배제)"""
    return sum(text.count(word) for word in PAST_WORDS)


def _jangae_terms(rules: JudgeRules) -> tuple[str, ...]:
    """장애타 채점에 쓰는 욕설·비하 표현 목록 (중복 제거)."""
    terms: list[str] = []
    for word in (*PROFANITY, *rules.banned_words, *MOCKING):
        if word and word not in terms:
            terms.append(word)
    return tuple(terms)


def _best_line(entries: list[Entry], rules: JudgeRules) -> str | None:
    best_text: str | None = None
    best_value = float("-inf")
    for entry in entries:
        text = entry.content.strip()
        if not text:
            continue
        value = min(len(text), 120) / 30.0
        value += sum(text.count(word) for word in LOGIC_WORDS) * 1.2
        value += sum(text.count(word) for word in REBUTTAL_WORDS) * 1.0
        value += len(URL_RE.findall(text)) * 3.0
        value += len(NUMBER_RE.findall(text)) * 0.5
        value += 0.8 if "?" in text else 0.0
        value += 2.0 if entry.replied_to_opponent else 0.0
        value -= _attack_word_hits(text, rules) * 2.0
        if value > best_value:
            best_value = value
            best_text = text
    return best_text


def _entry_points(entry: Entry, rules: JudgeRules) -> tuple[float, float]:
    """발언 하나에서 논리 신호와 공격 신호의 세기를 잰다."""
    text = entry.content
    if not text.strip():
        return 0.0, 0.0
    logic = (
        sum(text.count(word) for word in LOGIC_WORDS) * 2.2
        + sum(text.count(word) for word in REBUTTAL_WORDS) * 1.5
        + sum(text.count(word) for word in CITATION_WORDS) * 2.0
        + len(URL_RE.findall(text)) * 3.0
        + len(NUMBER_RE.findall(LIST_RE.sub("", text))) * 0.5
        + (2.0 if entry.replied_to_opponent else 0.0)
    )
    # 문장 부호만으로는 논리타가 되지 않도록, 다른 논리 신호가 있을 때만 더한다.
    if logic > 0.0:
        logic += min(len(SENTENCE_RE.findall(text)), 4) * 0.4
    attack = (
        _raw_attack_hits(text, rules) * 3.0
        + sum(text.count(word) for word in MOCKING) * 2.0
        + len(LAUGH_RE.findall(text)) * 2.0
    )
    return logic, attack


def style_report(entries: list[Entry], rules: JudgeRules = DEFAULT_RULES) -> StyleReport:
    """발언을 칸타(논리타)와 장애타로 나눠 센다."""
    report = StyleReport()
    seen: set[str] = set()
    best_kanta = (-1.0, -1)
    best_jangae = (-1.0, -1)

    for entry in entries:
        key = re.sub(r"\s+", "", entry.content)
        if not key or key in seen:
            report.neutral += 1
            continue
        seen.add(key)

        logic, attack = _entry_points(entry, rules)
        if logic == 0.0 and attack == 0.0:
            report.neutral += 1
            continue

        if attack > logic:
            report.jangae += 1
            rank = (attack, len(entry.content))
            if rank > best_jangae:
                best_jangae = rank
                report.jangae_line = entry.content.strip()
        else:
            report.kanta += 1
            rank = (logic, len(entry.content))
            if rank > best_kanta:
                best_kanta = rank
                report.kanta_line = entry.content.strip()

    typed = report.kanta + report.jangae
    if typed == 0:
        return report
    if report.kanta > report.jangae:
        report.dominant = STYLE_KANTA
        report.dominant_percent = round(report.kanta / typed * 100)
    elif report.jangae > report.kanta:
        report.dominant = STYLE_JANGAE
        report.dominant_percent = round(report.jangae / typed * 100)
    else:
        report.dominant = STYLE_MIXED
        report.dominant_percent = 50
    return report


def _score_jangae(entries: list[Entry], rules: JudgeRules) -> SideScore:
    """장애타 채점: 욕설을 얼마나 많이, 세게, 다양하게, 성실하게 썼는지 본다."""
    if not entries:
        score = _empty_score()
        score.categories = {name: 0.0 for name in JANGAE_CATEGORY_MAX}
        return score

    text = "\n".join(entry.content for entry in entries if entry.content)
    char_count = len(re.sub(r"\s", "", text))
    message_count = len(entries)
    terms = _jangae_terms(rules)
    hits = sum(text.count(word) for word in terms)
    distinct = sum(1 for word in terms if word in text)

    profanity = min(JANGAE_CATEGORY_MAX["욕설력"], hits * 2.5)
    power = min(JANGAE_CATEGORY_MAX["화력"], hits / message_count * 10)
    creativity = min(JANGAE_CATEGORY_MAX["독창성"], distinct * 4)

    normalized = [re.sub(r"\s+", "", entry.content) for entry in entries if entry.content.strip()]
    duplicate_count = len(normalized) - len(set(normalized))
    sincerity = max(
        0.0,
        min(JANGAE_CATEGORY_MAX["성실도"], message_count * 1.2 + char_count / 120) - duplicate_count * 1.0,
    )

    categories = {
        "욕설력": round(profanity, 1),
        "화력": round(power, 1),
        "독창성": round(creativity, 1),
        "성실도": round(sincerity, 1),
    }

    best_line: str | None = None
    best_rank = (-1, -1)
    for entry in entries:
        content = entry.content.strip()
        if not content:
            continue
        rank = (sum(content.count(word) for word in terms), len(content))
        if rank > best_rank:
            best_rank = rank
            best_line = content

    return SideScore(
        categories=categories,
        total=round(sum(categories.values()), 1),
        message_count=message_count,
        char_count=char_count,
        best_line=best_line,
        style=style_report(entries, rules),
    )


def _score_geunseong(entries: list[Entry], rules: JudgeRules) -> SideScore:
    """근성타 채점: 정해진 시간 동안 마지막까지 말을 이어 갔는지 본다."""
    if not entries:
        score = _empty_score()
        score.categories = {name: 0.0 for name in GEUNSEONG_CATEGORY_MAX}
        return score

    text = "\n".join(entry.content for entry in entries if entry.content)
    char_count = len(re.sub(r"\s", "", text))
    message_count = len(entries)
    window = rules.window_end - rules.window_start if rules.window_end > rules.window_start else 0.0

    if window > 0:
        # 시작부터 마지막 발언까지 버틴 비율
        times = [min(max(entry.at, rules.window_start), rules.window_end) for entry in entries]
        held = min(max(max(times) - rules.window_start, 0.0), window)
        endurance = min(
            GEUNSEONG_CATEGORY_MAX["지속력"], held / window * GEUNSEONG_CATEGORY_MAX["지속력"]
        )
        # 진행 시간을 4구간으로 나눠 발언이 있는 구간 수를 센다
        covered = {min(int((at - rules.window_start) / window * 4), 3) for at in times}
        steadiness = len(covered) / 4 * GEUNSEONG_CATEGORY_MAX["꾸준함"]
    else:
        # 시간 정보가 없으면 발언 수로 대신한다
        endurance = min(GEUNSEONG_CATEGORY_MAX["지속력"], message_count * 4.0)
        steadiness = min(GEUNSEONG_CATEGORY_MAX["꾸준함"], message_count * 4.0)

    volume = min(GEUNSEONG_CATEGORY_MAX["물량"], message_count * 1.2 + char_count / 100)

    normalized = [re.sub(r"\s+", "", entry.content) for entry in entries if entry.content.strip()]
    duplicate_count = len(normalized) - len(set(normalized))
    sincerity = max(
        0.0,
        min(GEUNSEONG_CATEGORY_MAX["성실도"], message_count * 1.2 + char_count / 120) - duplicate_count * 1.0,
    )

    categories = {
        "지속력": round(endurance, 1),
        "물량": round(volume, 1),
        "꾸준함": round(steadiness, 1),
        "성실도": round(sincerity, 1),
    }

    best_line: str | None = None
    best_rank = (-1, -1.0)
    for entry in entries:
        content = entry.content.strip()
        if not content:
            continue
        rank = (len(content), entry.at)
        if rank > best_rank:
            best_rank = rank
            best_line = content

    return SideScore(
        categories=categories,
        total=round(sum(categories.values()), 1),
        message_count=message_count,
        char_count=char_count,
        best_line=best_line,
        style=style_report(entries, rules),
    )


def score_side(entries: list[Entry], rules: JudgeRules = DEFAULT_RULES) -> SideScore:
    """발언 목록 하나를 채점한다. (판정과 현황 표시에 함께 쓴다)"""
    if rules.geunseong:
        return _score_geunseong(entries, rules)
    if rules.jangae:
        return _score_jangae(entries, rules)
    if not entries:
        return _empty_score()

    text = "\n".join(entry.content for entry in entries if entry.content)
    char_count = len(re.sub(r"\s", "", text))
    message_count = len(entries)

    # 논리력 (25): 연결어, 문장 수, 번호·글머리 구조
    logic_hits = sum(text.count(word) for word in LOGIC_WORDS)
    sentence_count = len(SENTENCE_RE.findall(text))
    structure_count = len(STRUCTURE_RE.findall(text))
    logic = min(
        CATEGORY_MAX["논리력"],
        logic_hits * 2.2
        + min(max(sentence_count - 1, 0), 8) * 0.6
        + min(structure_count, 5) * 1.5,
    )

    # 근거력 (25): 링크, 숫자, 출처 표현, 첨부 파일
    text_without_lists = LIST_RE.sub("", text)
    url_count = len(URL_RE.findall(text))
    number_count = len(NUMBER_RE.findall(text_without_lists))
    citation_count = sum(text.count(word) for word in CITATION_WORDS)
    attachment_count = sum(entry.attachments for entry in entries)
    evidence = min(
        CATEGORY_MAX["근거력"],
        url_count * 7 + number_count * 1.5 + citation_count * 3 + attachment_count * 4,
    )

    # 반박력 (20): 반박 표현, 상대 메시지에 대한 답장, 반문(물음표)
    rebuttal_hits = sum(text.count(word) for word in REBUTTAL_WORDS)
    reply_count = sum(1 for entry in entries if entry.replied_to_opponent)
    question_count = min(text.count("?"), 6)
    rebuttal = min(
        CATEGORY_MAX["반박력"],
        rebuttal_hits * 2 + min(reply_count, 3) * 4 + question_count * 0.5,
    )

    # 태도 (20): 감점 방식. 욕설·금지어는 서버 설정 감점 폭을 따른다.
    # 칸타에서는 욕설을 감점하지 않고, 과거 언급이 있으면 실격이다.
    profanity_hits = _attack_word_hits(text, rules)
    mocking_hits = sum(text.count(word) for word in MOCKING) + len(LAUGH_RE.findall(text))
    past_count = past_hits(text) if rules.forbid_past else 0
    if past_count:
        manner = 0.0
    else:
        manner = max(
            0.0,
            CATEGORY_MAX["태도"] - profanity_hits * rules.profanity_penalty - mocking_hits * 1.0,
        )

    # 성실도 (10): 발언 수와 글자 수, 같은 말 도배는 감점
    normalized = [re.sub(r"\s+", "", entry.content) for entry in entries if entry.content.strip()]
    duplicate_count = len(normalized) - len(set(normalized))
    sincerity = max(
        0.0,
        min(CATEGORY_MAX["성실도"], message_count * 1.2 + char_count / 120) - duplicate_count * 1.0,
    )

    categories = {
        "논리력": round(logic, 1),
        "근거력": round(evidence, 1),
        "반박력": round(rebuttal, 1),
        "태도": round(manner, 1),
        "성실도": round(sincerity, 1),
    }

    notes: list[str] = []
    if profanity_hits:
        if rules.allow_profanity:
            label = "금지어"
        else:
            label = "욕설·금지어" if rules.banned_words else "욕설"
        notes.append(f"{label} {profanity_hits}회")
    if mocking_hits:
        notes.append(f"비하·조롱 {mocking_hits}회")
    if past_count:
        notes.append(f"과거 언급 {past_count}회 (실격)")
    if duplicate_count:
        notes.append(f"같은 말 도배 {duplicate_count}회")

    return SideScore(
        categories=categories,
        total=round(sum(categories.values()), 1),
        message_count=message_count,
        char_count=char_count,
        best_line=_best_line(entries, rules),
        notes=notes,
        style=style_report(entries, rules),
        disqualified=bool(past_count),
    )


def disqualification_summary(a_dq: bool, b_dq: bool) -> str:
    """실격이 있을 때 판정 총평 첫 문장."""
    if a_dq and b_dq:
        return "양쪽 모두 과거 언급으로 실격입니다."
    if a_dq:
        return "A가 과거 언급으로 실격 처리되어 B가 승리했습니다."
    if b_dq:
        return "B가 과거 언급으로 실격 처리되어 A가 승리했습니다."
    return ""


def _summary(winner: Literal["a", "b", "tie"], a: SideScore, b: SideScore, margin: float) -> str:
    if a.disqualified or b.disqualified:
        return disqualification_summary(a.disqualified, b.disqualified)
    if winner == "tie":
        return "양쪽 점수가 똑같이 팽팽한 승부였습니다."
    win, lose = (a, b) if winner == "a" else (b, a)
    parts: list[str] = []
    if win.message_count == 0 or lose.message_count == 0:
        parts.append("한쪽이 발언 없이 침묵해 기권 처리되었습니다.")
    elif margin >= 25:
        parts.append("압도적인 차이였습니다.")
    elif margin >= 12:
        parts.append("꽤 명확한 승부였습니다.")
    elif margin >= 4:
        parts.append("승부가 갈렸습니다.")
    else:
        parts.append("아주 근소한 차이였습니다.")
    if win.notes:
        parts.append(f"다만 승자도 감점이 있었습니다({', '.join(win.notes)}).")
    if lose.notes:
        parts.append(f"패자는 {', '.join(lose.notes)} 감점이 뼈아팠습니다.")
    return " ".join(parts)


def judge(
    entries_a: list[Entry],
    entries_b: list[Entry],
    rules: JudgeRules = DEFAULT_RULES,
) -> Verdict:
    """양쪽 발언을 채점하고 승자를 정한다."""
    a = score_side(entries_a, rules)
    b = score_side(entries_b, rules)
    diff = a.total - b.total
    if a.disqualified or b.disqualified:
        # 과거 언급 금지(과거배제) 위반: 점수와 상관없이 실격 처리한다.
        if a.disqualified and b.disqualified:
            winner: Literal["a", "b", "tie"] = "tie"
        elif a.disqualified:
            winner = "b"
        else:
            winner = "a"
    elif abs(diff) < 0.05:
        winner = "tie"
    elif diff > 0:
        winner = "a"
    else:
        winner = "b"
    margin = round(abs(diff), 1)
    return Verdict(
        winner=winner,
        a=a,
        b=b,
        margin=margin,
        summary=_summary(winner, a, b, margin),
    )
