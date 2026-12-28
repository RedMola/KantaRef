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

# 칸타 전용 채점 항목: 욕설과 논리로 상대를 공격하는 욕배틀 실력을 본다.
# 카운트다운 타자(칸타)는 욕설이 허용이고 태도 점수를 매기지 않는다.
KANTA_CATEGORY_MAX: dict[str, int] = {
    "공격력": 30,
    "꼬투리": 25,
    "받아치기": 25,
    "센스": 10,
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

# 기본 키배 태도 감점, 칸타·장애타 공격력 판정에 쓰는 욕설
PROFANITY = (
    "시발", "씨발", "시바", "씨바", "ㅅㅂ", "ㅆㅂ", "병신", "븅신", "ㅄ", "지랄", "염병",
    "꺼져", "닥쳐", "개소리", "헛소리", "미친", "정신 나갔", "뇌가 없", "찐따", "급식충",
    "틀딱", "한심", "멍청", "바보", "등신", "개같", "또라이", "개년", "개놈", "개자식",
    "후레자식",
)

# 기본 키배 태도 감점, 칸타·장애타 공격력 판정에 쓰는 비하·조롱 표현
# '수준', '알바', '코미디'처럼 평범한 말도 걸리는 단어는 조롱할 때 쓰는 형태만 넣는다.
MOCKING = (
    "니가 뭔데", "너나 잘", "수준 떨어", "수준도 안", "수준 보소", "수준이네", "수준이다",
    "수준낮", "어쩌라고", "그래서 뭐", "초딩", "국평오", "알바 뛰", "알바냐", "알바질",
    "웃기고 있네", "웃긴다", "말도 안 되는 소리", "코미디냐", "코미디 하네", "쇼 하네",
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

# 칸타 꼬투리: 상대 말의 허점·모순·오타를 집어 공격하는 표현
EXPLOIT_WORDS = (
    "오타", "틀렸", "잘못", "말이 안", "말도 안", "그건", "그게", "네 말", "니 말",
    "너 말", "그 주장", "그 말은", "허점", "꼬투리", "근거가 없", "증명", "반박",
    "뭔 소리", "무슨 소리", "어이없", "웃기", "개소리", "헛소리", "정신",
)

# 칸타 받아치기: 상대 공격을 방어하거나 반박으로 되받아치는 표현
COUNTER_WORDS = (
    "하지만", "그렇지만", "그런데", "오히려", "반대로", "어째서", "아니다", "아니라",
    "아닌데", "그렇지 않", "않다", "그렇게 따지면", "역으로", "되받아", "니가", "네가",
    "너나", "그래서 뭐", "어쩌라고",
)


@dataclass(frozen=True)
class JudgeRules:
    """서버별·경기별 판정 규칙. 기본값은 코드에 박힌 목록 그대로다."""

    banned_words: tuple[str, ...] = ()
    profanity_penalty: float = 3.0  # 기본 키배: 욕설·금지어 1회당 태도 감점
    forbid_past: bool = False  # 칸타: 과거 언급 금지 (과거배제). 어기면 실격
    kanta: bool = False  # 칸타: 욕설·꼬투리·받아치기·센스로 채점 (태도 점수 없음)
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
class SideScore:
    categories: dict[str, float]
    total: float
    message_count: int
    char_count: int
    best_line: str | None
    notes: list[str] = field(default_factory=list)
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


def _attack_word_hits(text: str, rules: JudgeRules) -> int:
    """기본 키배의 태도 감점 대상이 되는 욕설·금지어 횟수."""
    return _banned_hits(text, rules) + term_hits(text, PROFANITY)


# '아까워', '아깝다'처럼 과거 언급이 아닌 말은 빼고 센다.
PAST_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(r"아까(?!워|우|운|웠|웁)") if word == "아까" else re.compile(re.escape(word))
    for word in PAST_WORDS
) + (re.compile(r"그\s+때"),)

# 일반 단어가 조롱·욕설로 잘못 세어지는 경우를 막는 예외
TERM_EXCEPTIONS: dict[str, re.Pattern[str]] = {
    "미친": re.compile(r"미친(?!\s*영향)"),
}


def term_hits(text: str, terms: tuple[str, ...] | list[str]) -> int:
    """표현 목록이 글에 나온 횟수. 일부 표현은 예외를 두고 센다."""
    total = 0
    for word in terms:
        if not word:
            continue
        pattern = TERM_EXCEPTIONS.get(word)
        if pattern is not None:
            total += len(pattern.findall(text))
        else:
            total += text.count(word)
    return total


def past_hits(text: str) -> int:
    """과거 언급 표현 횟수. (칸타 과거배제)"""
    return sum(len(pattern.findall(text)) for pattern in PAST_PATTERNS)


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
    hits = term_hits(text, terms)
    distinct = sum(1 for word in terms if term_hits(text, (word,)) > 0)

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
        rank = (term_hits(content, terms), len(content))
        if rank > best_rank:
            best_rank = rank
            best_line = content

    return SideScore(
        categories=categories,
        total=round(sum(categories.values()), 1),
        message_count=message_count,
        char_count=char_count,
        best_line=best_line,
    )


def _score_kanta(entries: list[Entry], rules: JudgeRules) -> SideScore:
    """칸타 채점: 욕설과 논리로 상대를 공격하는 욕배틀 실력을 본다."""
    if not entries:
        score = _empty_score()
        score.categories = {name: 0.0 for name in KANTA_CATEGORY_MAX}
        return score

    text = "\n".join(entry.content for entry in entries if entry.content)
    char_count = len(re.sub(r"\s", "", text))
    message_count = len(entries)

    attack_terms = tuple(
        dict.fromkeys(word for word in (*PROFANITY, *MOCKING, *rules.banned_words) if word)
    )
    attack_hits = term_hits(text, attack_terms)
    distinct_attacks = sum(1 for word in attack_terms if term_hits(text, (word,)) > 0)
    exploit_hits = term_hits(text, EXPLOIT_WORDS)
    counter_hits = term_hits(text, COUNTER_WORDS)
    reply_count = sum(1 for entry in entries if entry.replied_to_opponent)
    question_count = min(text.count("?"), 5)

    attack = min(KANTA_CATEGORY_MAX["공격력"], attack_hits * 2.0)
    exploit = min(
        KANTA_CATEGORY_MAX["꼬투리"], exploit_hits * 2.0 + min(reply_count, 3) * 4
    )
    counter = min(
        KANTA_CATEGORY_MAX["받아치기"], counter_hits * 1.5 + question_count * 1.5
    )
    sense = min(
        KANTA_CATEGORY_MAX["센스"],
        distinct_attacks * 2.5 + len(LAUGH_RE.findall(text)) * 1.0,
    )

    normalized = [re.sub(r"\s+", "", entry.content) for entry in entries if entry.content.strip()]
    duplicate_count = len(normalized) - len(set(normalized))
    sincerity = max(
        0.0,
        min(KANTA_CATEGORY_MAX["성실도"], message_count * 1.2 + char_count / 120)
        - duplicate_count * 1.0,
    )

    categories = {
        "공격력": round(attack, 1),
        "꼬투리": round(exploit, 1),
        "받아치기": round(counter, 1),
        "센스": round(sense, 1),
        "성실도": round(sincerity, 1),
    }

    best_line: str | None = None
    best_rank = float("-inf")
    for entry in entries:
        content = entry.content.strip()
        if not content:
            continue
        rank = (
            term_hits(content, attack_terms) * 2.0
            + term_hits(content, EXPLOIT_WORDS) * 2.0
            + term_hits(content, COUNTER_WORDS) * 1.5
            + (4.0 if entry.replied_to_opponent else 0.0)
            + len(content) / 120
        )
        if rank > best_rank:
            best_rank = rank
            best_line = content

    past_count = past_hits(text) if rules.forbid_past else 0
    notes: list[str] = []
    if past_count:
        notes.append(f"과거 언급 {past_count}회 (실격)")
    if duplicate_count:
        notes.append(f"같은 말 도배 {duplicate_count}회")

    return SideScore(
        categories=categories,
        total=round(sum(categories.values()), 1),
        message_count=message_count,
        char_count=char_count,
        best_line=best_line,
        notes=notes,
        disqualified=bool(past_count),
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
    )


def score_side(entries: list[Entry], rules: JudgeRules = DEFAULT_RULES) -> SideScore:
    """발언 목록 하나를 채점한다. (판정과 현황 표시에 함께 쓴다)"""
    if rules.kanta:
        return _score_kanta(entries, rules)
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
    mocking_hits = term_hits(text, MOCKING) + len(LAUGH_RE.findall(text))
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
