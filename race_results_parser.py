from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Iterable

import cv2
import numpy as np
import pytesseract


TYRE_NAMES = {
    "R": "Soft",
    "Y": "Medium",
    "W": "Hard",
    "G": "Intermediate",
    "B": "Wet",
}


@dataclass
class ParsedRace:
    circuit: str
    fastest_lap_driver: str
    fastest_lap_time: str
    pole_driver: str
    pole_time: str
    driver_of_the_day: str
    results: list[dict[str, str]]
    warnings: list[str]


def _ocr(
    image: np.ndarray,
    psm: int = 7,
    whitelist: str | None = None,
    scale: int = 4,
    adaptive: bool = False,
) -> str:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if adaptive:
        processed = cv2.adaptiveThreshold(
            gray,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            9,
            2,
        )
    else:
        processed = gray
    processed = cv2.resize(
        processed, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC
    )
    config = f"--psm {psm}"
    if whitelist:
        config += f" -c tessedit_char_whitelist={whitelist}"
    return pytesseract.image_to_string(processed, config=config).strip()


def _normalize_time(value: str) -> str:
    value = value.strip().replace(",", ".").replace(" ", "")
    # The supplied layout is H:MM:SS,mmm. Search for the one-digit hour
    # anywhere in the OCR result so a duplicated leading "1" is discarded.
    m = re.search(r"(\d{1,2})[:.](\d{2})[:.](\d{2})[.,](\d{3})", value)
    if m:
        return f"{m.group(1)[-1]}:{m.group(2)}:{m.group(3)}.{m.group(4)}"
    m = re.search(r"(\d):(\d{2}):(\d{2})[.,](\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)}:{m.group(3)}.{m.group(4)}"
    # Accept game-style minute:second:millisecond, e.g. 1:35:825,
    # and normalize it to minute:second.millisecond.
    # OCR can occasionally duplicate one digit in the seconds field,
    # for example 27:535,657 for the visible 27:53,657.
    m = re.search(r"(\d{1,2}):(\d{2})(\d{2})[.,](\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)}:{m.group(3)}.{m.group(4)}"
    m = re.search(r"(\d{1,2}):(\d{3})[.,](\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)[:2]}.{m.group(3)}"
    m = re.search(r"(\d{1,2}):(\d{2}):(\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)}.{m.group(3)}"
    m = re.search(r"(\d{1,2}):(\d{2})[.,](\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)}.{m.group(3)}"
    return ""


def _read_time_candidates(image: np.ndarray) -> list[tuple[str, int]]:
    """Read a finish/lap time through several OCR preprocessors."""
    if image.size == 0:
        return []
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    variants = [
        ("median", cv2.medianBlur(gray, 3), 2),
        ("threshold", cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY)[1], 4),
        ("adaptive", cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 5), 4),
        ("median210", cv2.threshold(cv2.medianBlur(gray, 3), 210, 255, cv2.THRESH_BINARY)[1], 3),
        ("gaussian170", cv2.threshold(cv2.GaussianBlur(gray, (3, 3), 0), 170, 255, cv2.THRESH_BINARY)[1], 4),
        ("gray", gray, 1),
    ]
    candidates: list[tuple[str, int]] = []
    for _, processed, weight in variants:
        for psm in (7, 6):
            text = pytesseract.image_to_string(
                cv2.resize(processed, None, fx=7, fy=7, interpolation=cv2.INTER_CUBIC),
                config=f"--psm {psm} -c tessedit_char_whitelist=0123456789:,."
            ).strip()
            normalized = _normalize_time(text)
            if normalized:
                candidates.append((normalized, weight))
                break
    return candidates

def _cohere_result_times(rows: list[dict[str, str]], candidates_by_row: list[list[tuple[str, int]]]) -> None:
    """Use the winner row as the race-time prefix anchor, then preserve finish order."""
    if not rows:
        return

    def parts(value: str) -> tuple[int, int, int, int] | None:
        match = re.fullmatch(r"(\d):(\d{2}):(\d{2})\.(\d{3})", value)
        if not match:
            return None
        return (
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
            int(match.group(4)),
        )

    if not candidates_by_row or not candidates_by_row[0]:
        return

    first_valid = []
    for value, weight in candidates_by_row[0]:
        parsed = parts(value)
        if parsed:
            first_valid.append((weight, parsed, value))
    if not first_valid:
        return

    first_valid.sort(key=lambda item: item[0], reverse=True)
    anchor = first_valid[0][1]
    prefix = (anchor[0], anchor[1])
    prefix_text = f"{prefix[0]}:{prefix[1]:02d}:"

    for row, candidates in zip(rows, candidates_by_row):
        valid = []
        for value, weight in candidates:
            parsed = parts(value)
            if parsed:
                valid.append((weight, parsed))
        if not valid:
            continue

        same_prefix = [
            item for item in valid
            if item[1][0] == prefix[0] and item[1][1] == prefix[1]
        ]
        pool = same_prefix or valid
        _, parsed = max(pool, key=lambda item: item[0])
        row["time"] = f"{prefix_text}{parsed[2]:02d}.{parsed[3]:03d}"


def _reconcile_race_times_and_gaps(
    rows: list[dict[str, str]],
    gap_candidates_by_row: list[list[tuple[float, int]]],
) -> None:
    """Use full-row OCR plus the displayed Gap column to reconcile both fields."""
    def to_ms(value: str) -> int | None:
        match = re.fullmatch(r"(\d+):(\d{2}):(\d{2})\.(\d{3})", value.strip())
        if not match:
            return None
        return (
            int(match.group(1)) * 3_600_000
            + int(match.group(2)) * 60_000
            + int(match.group(3)) * 1_000
            + int(match.group(4))
        )

    def from_ms(value: int) -> str:
        return f"{value / 1000:.3f}"

    times = [to_ms(row.get("time", "")) for row in rows]
    winner_ms = next((value for value in times if value is not None), None)
    if winner_ms is None:
        return

    for index, value in enumerate(times):
        if value is None:
            continue
        inferred_gap = max(0, value - winner_ms)
        candidates = gap_candidates_by_row[index] if index < len(gap_candidates_by_row) else []

        if candidates:
            # Prefer the OCR gap that is numerically closest to the finish-time
            # difference. This fixes cases like "412,521" -> "+12,521".
            chosen_gap, _ = min(
                candidates,
                key=lambda item: abs(int(round(item[0] * 1000)) - inferred_gap),
            )
            gap_ms = max(0, int(round(chosen_gap * 1000)))
        else:
            gap_ms = inferred_gap

        rows[index]["gap"] = f"+{from_ms(gap_ms)}"
        if index == 0:
            continue

        rows[index]["time"] = _format_time_ms(winner_ms + gap_ms)


def _format_time_ms(total_ms: int) -> str:
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(remainder, 1_000)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{milliseconds:03d}"


def _read_gap_candidates(image: np.ndarray) -> list[str]:
    """Read displayed FGC gaps through multiple OCR passes."""
    if image.size == 0:
        return []
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    variants = [
        gray,
        cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY)[1],
        cv2.threshold(cv2.GaussianBlur(gray, (3, 3), 0), 170, 255, cv2.THRESH_BINARY)[1],
        cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY, 31, 5
        ),
    ]
    candidates: list[str] = []
    for processed in variants:
        enlarged = cv2.resize(
            processed, None, fx=7, fy=7, interpolation=cv2.INTER_CUBIC
        )
        for psm in (7, 6):
            text = pytesseract.image_to_string(
                enlarged,
                config=(
                    f"--psm {psm} "
                    "-c tessedit_char_whitelist=0123456789:,.+-Laps"
                ),
            ).strip()
            normalized = _normalize_gap(text)
            if normalized and normalized not in candidates:
                candidates.append(normalized)
    return candidates


def _normalize_gap(value: str) -> str:
    value = value.strip().replace(",", ".")
    m = re.search(r"\+\s*(\d+(?:\.\d{3})?)\s*Laps?", value, re.I)
    if m:
        return f"+{m.group(1)} Laps"
    m = re.search(r"\+\s*(\d+)[.,](\d{3})", value)
    if m:
        return f"+{m.group(1)}.{m.group(2)}"
    return ""


def _canonicalize(raw: str, choices: Iterable[str] | None, threshold: float = 0.88) -> str:
    raw = re.sub(r"\s+", " ", raw).strip()
    if not raw or not choices:
        return ""
    choices = [str(choice).strip() for choice in choices if str(choice).strip()]
    if not choices:
        return ""
    def norm(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", value.casefold())
    raw_tokens = raw.split()
    candidates = [raw]
    for width in range(1, min(4, len(raw_tokens)) + 1):
        for start in range(0, len(raw_tokens) - width + 1):
            candidates.append(" ".join(raw_tokens[start:start + width]))
    best_name, best_score = "", 0.0
    for candidate in candidates:
        candidate_norm = norm(candidate)
        if not candidate_norm:
            continue
        for choice in choices:
            score = difflib.SequenceMatcher(None, candidate_norm, norm(choice)).ratio()
            if score > best_score:
                best_score, best_name = score, choice
    return best_name if best_score >= threshold else ""



class ScreenshotParseError(ValueError):
    """Structured parser failure so logs identify the exact OCR stage."""

    def __init__(self, stage: str, reason: str):
        self.stage = stage
        self.reason = reason
        super().__init__(f"{stage}: {reason}")


@dataclass(frozen=True)
class _OCRToken:
    text: str
    confidence: float
    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width


def _ocr_tokens(image: np.ndarray) -> list[_OCRToken]:
    """OCR the screenshot once and keep spatial information for row parsing."""
    if image.size == 0:
        return []
    data = pytesseract.image_to_data(
        image,
        config="--psm 11",
        output_type=pytesseract.Output.DICT,
    )
    tokens: list[_OCRToken] = []
    for i, raw in enumerate(data.get("text", [])):
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            confidence = float(data["conf"][i])
        except (TypeError, ValueError, IndexError):
            confidence = -1
        if confidence < 8:
            continue
        try:
            tokens.append(
                _OCRToken(
                    text=text,
                    confidence=confidence,
                    x=float(data["left"][i]),
                    y=float(data["top"][i]),
                    width=float(data["width"][i]),
                    height=float(data["height"][i]),
                )
            )
        except (TypeError, ValueError, IndexError):
            continue
    return tokens


def _token_norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


_HEADER_ALIASES = {
    "pos": {"pos", "position"},
    "name": {"name", "driver"},
    "team": {"team"},
    "grid": {"grid"},
    "time": {"time", "laptime", "lap"},
    "gap": {"gap", "delta", "interval", "difference", "diff"},
    "stops": {"stops", "stop", "tyres", "tyre", "tires", "tire"},
}


def _find_header_anchors(
    tokens: list[_OCRToken],
    image_height: int,
) -> tuple[dict[str, float], float | None]:
    """Find whatever result columns the screenshot actually exposes."""
    candidates: list[tuple[str, _OCRToken]] = []
    for token in tokens:
        if token.y > image_height * 0.45:
            continue
        normalized = _token_norm(token.text)
        for field, aliases in _HEADER_ALIASES.items():
            if normalized in aliases:
                candidates.append((field, token))
                break

    if not candidates:
        return {}, None

    # Header labels are a horizontal group. Pick the y-band with the most
    # distinct result-column labels; this avoids Fastest/Pole/DoTD metadata.
    candidates.sort(key=lambda item: item[1].y + item[1].height / 2)
    bands: list[list[tuple[str, _OCRToken]]] = []
    band_tolerance = 45.0
    for item in candidates:
        center_y = item[1].y + item[1].height / 2
        if not bands:
            bands.append([item])
            continue
        previous_y = np.median([
            t.y + t.height / 2 for _, t in bands[-1]
        ])
        if abs(center_y - previous_y) <= band_tolerance:
            bands[-1].append(item)
        else:
            bands.append([item])

    def score_band(band: list[tuple[str, _OCRToken]]) -> tuple[int, float, float]:
        unique = len({field for field, _ in band})
        median_y = float(np.median([t.y + t.height / 2 for _, t in band]))
        return unique, -median_y, -float(np.mean([t.confidence for _, t in band]))

    band = max(bands, key=score_band)
    anchors: dict[str, tuple[float, float]] = {}
    for field, token in band:
        center_x = token.x + token.width / 2
        center_y = token.y + token.height / 2
        current = anchors.get(field)
        if current is None or token.confidence > current[1]:
            anchors[field] = (center_x, token.confidence)

    result = {field: value[0] for field, value in anchors.items()}
    header_y = float(np.median([
        token.y + token.height / 2 for field, token in band
    ]))
    return result, header_y


def _known_phrase_matches(
    tokens: list[_OCRToken],
    choices: Iterable[str],
    x_min: float = 0.0,
    x_max: float | None = None,
    threshold: float = 0.70,
) -> list[tuple[float, str, float]]:
    """Match known names against adjacent OCR tokens and return score/name/y."""
    choices = [str(choice).strip() for choice in choices if str(choice).strip()]
    if not choices or not tokens:
        return []

    ordered = [
        token for token in sorted(tokens, key=lambda item: (item.y + item.height / 2, item.x))
        if token.x >= x_min and (x_max is None or token.right <= x_max)
    ]
    matches: list[tuple[float, str, float]] = []

    # Rows are visually horizontal; allow a small vertical drift between words.
    for index, token in enumerate(ordered):
        row_tokens = [
            candidate for candidate in ordered
            if abs(
                (candidate.y + candidate.height / 2)
                - (token.y + token.height / 2)
            ) <= 38
        ]
        row_tokens.sort(key=lambda item: item.x)
        try:
            start = next(i for i, candidate in enumerate(row_tokens) if candidate is token)
        except StopIteration:
            continue
        for width in range(1, min(4, len(row_tokens) - start) + 1):
            phrase_tokens = row_tokens[start:start + width]
            phrase = " ".join(item.text for item in phrase_tokens)
            normalized = _token_norm(phrase)
            if not normalized:
                continue
            for choice in choices:
                choice_norm = _token_norm(choice)
                score = difflib.SequenceMatcher(None, normalized, choice_norm).ratio()
                # A strong exact token inside a longer name is useful when OCR
                # damages one word, but never accept a very short random token.
                if score >= threshold:
                    y = float(np.mean([
                        item.y + item.height / 2 for item in phrase_tokens
                    ]))
                    matches.append((score, choice, y))
    return matches


def _merge_row_centers(centers: list[tuple[float, str, float]]) -> list[tuple[float, str, float]]:
    """Merge duplicate OCR matches belonging to the same visual row."""
    if not centers:
        return []
    centers = sorted(centers, key=lambda item: item[2])
    merged: list[tuple[float, str, float]] = []
    for score, name, y in centers:
        if not merged or abs(y - merged[-1][2]) > 55:
            merged.append((score, name, y))
            continue
        if score > merged[-1][0]:
            merged[-1] = (score, name, y)
        else:
            # Keep the row center stable even when two OCR phrases matched it.
            old_score, old_name, old_y = merged[-1]
            merged[-1] = (old_score, old_name, (old_y + y) / 2)
    return merged


def _cluster_result_rows(
    tokens: list[_OCRToken],
    header_y: float | None,
    known_drivers: list[str],
    anchors: dict[str, float],
    image_height: int,
) -> list[tuple[float, list[_OCRToken], str]]:
    """Build result rows from OCR text y-clusters, never table lines/counts."""
    data_tokens = [
        token for token in tokens
        if header_y is None
        or token.y + token.height / 2 > header_y + 45
    ]
    if not data_tokens:
        return []

    # First use roster identity as a high-value row anchor. This is validation
    # data only: it does not create rows or decide how many rows must exist.
    driver_matches = _known_phrase_matches(
        data_tokens,
        known_drivers,
        x_min=anchors.get("name", 0) + 35 if "name" in anchors else 0,
        x_max=anchors.get("team", image_height * 2),
        threshold=0.70,
    )
    driver_rows = _merge_row_centers(driver_matches)

    # Fallback is still screenshot-only: cluster OCR boxes by y and retain
    # clusters that look like result rows (position/time/name/team evidence).
    heights = [token.height for token in data_tokens if token.height > 0]
    row_gap = max(28.0, min(62.0, float(np.median(heights) * 2.2))) if heights else 40.0
    ordered = sorted(data_tokens, key=lambda item: item.y + item.height / 2)
    clusters: list[list[_OCRToken]] = []
    for token in ordered:
        center_y = token.y + token.height / 2
        if not clusters:
            clusters.append([token])
            continue
        previous_y = np.median([
            item.y + item.height / 2 for item in clusters[-1]
        ])
        if abs(center_y - previous_y) <= row_gap:
            clusters[-1].append(token)
        else:
            clusters.append([token])

    def looks_like_result(cluster: list[_OCRToken]) -> bool:
        text = " ".join(item.text for item in cluster)
        has_time = bool(re.search(r"\d{1,2}:\d{2}", text))
        has_laps = bool(re.search(r"\bDNF\b|\bLaps?\b", text, re.I))
        has_position = False
        if "pos" in anchors and "name" in anchors:
            pos_limit = (anchors["pos"] + anchors["name"]) / 2
            has_position = any(
                item.x < pos_limit + 25
                and re.fullmatch(
                    r"(?:\d{1,2}|DNF)",
                    re.sub(r"[^0-9A-Za-z]", "", item.text),
                    re.I,
                )
                for item in cluster
            )
        has_name_area = bool(
            "name" in anchors
            and "team" in anchors
            and any(
                anchors["name"] + 35 <= item.x <= anchors["team"] - 35
                and not re.fullmatch(r"\d+", item.text)
                for item in cluster
            )
        )
        has_team_area = bool(
            "team" in anchors
            and any(item.x >= anchors["team"] - 35 for item in cluster)
        )
        # Header metadata can contain a time but does not contain result-row
        # position/name/team evidence. Never treat a lone time as a result row.
        return (
            has_position
            or (has_name_area and (has_time or has_team_area or has_laps))
            or (has_team_area and (has_time or has_laps))
        )

    cluster_rows: list[tuple[float, list[_OCRToken]]] = []
    for cluster in clusters:
        if not looks_like_result(cluster):
            continue
        center_y = float(np.median([
            item.y + item.height / 2 for item in cluster
        ]))
        cluster_rows.append((center_y, cluster))

    # If the strict evidence test rejects every cluster, recover rows from
    # the screenshot's detected Name column. This is still screenshot-driven:
    # no fixed row count, driver order, or table coordinates are introduced.
    if not cluster_rows and "name" in anchors:
        name_left = anchors["name"] - 35
        name_right = anchors.get("team", image_height * 2) - 35
        fallback_rows: list[tuple[float, list[_OCRToken]]] = []
        for cluster in clusters:
            name_tokens = [
                token for token in cluster
                if name_left <= token.x <= name_right
                and not re.fullmatch(r"[+\-]?\d+(?:[.,]\d+)?", token.text)
            ]
            if not name_tokens:
                continue
            center_y = float(np.median([
                item.y + item.height / 2 for item in cluster
            ]))
            fallback_rows.append((center_y, cluster))
        cluster_rows = fallback_rows

    # If driver anchors exist, use them to select/label the screenshot rows.
    # Missing driver OCR does not manufacture a row; the generic cluster remains
    # available so the row can be repaired from its other visible fields.
    result: list[tuple[float, list[_OCRToken], str]] = []
    for center_y, cluster in cluster_rows:
        label = ""
        nearest = [
            item for item in driver_rows
            if abs(item[2] - center_y) <= max(row_gap, 55)
        ]
        if nearest:
            nearest.sort(key=lambda item: (abs(item[2] - center_y), -item[0]))
            label = nearest[0][1]
        result.append((center_y, cluster, label))

    # Driver OCR can occasionally be the only clean signal for a row whose
    # position/time OCR failed. Add such rows, still using only screenshot OCR.
    existing_y = [row[0] for row in result]
    for score, name, y in driver_rows:
        if not any(abs(y - current) <= 55 for current in existing_y):
            cluster = [
                token for token in data_tokens
                if abs((token.y + token.height / 2) - y) <= row_gap
            ]
            result.append((y, cluster, name))

    result.sort(key=lambda item: item[0])
    return result


def _row_tokens_text(
    row_tokens: list[_OCRToken],
    left: float,
    right: float,
) -> list[_OCRToken]:
    return sorted(
        [
            token for token in row_tokens
            if token.x + token.width >= left and token.x <= right
        ],
        key=lambda item: item.x,
    )


def _tokens_to_text(tokens: list[_OCRToken]) -> str:
    return " ".join(token.text for token in tokens).strip()


def _position_crop_candidates(image: np.ndarray, anchors: dict[str, float], center_y: float) -> list[tuple[str, int]]:
    """Read the displayed Pos cell with several visual preprocessors.

    The Pos box can have a colored background, so whole-image OCR may miss it.
    Candidates are still derived only from the screenshot; no roster/order is
    used to create a result row.
    """
    if image.size == 0 or "pos" not in anchors or "name" not in anchors:
        return []
    h, w = image.shape[:2]
    gap = max(40.0, anchors["name"] - anchors["pos"])
    left = max(0, int(anchors["pos"] - gap * 0.60))
    right = min(w, int(anchors["pos"] + gap * 0.60))
    top = max(0, int(center_y - 58))
    bottom = min(h, int(center_y + 58))
    crop = image[top:bottom, left:right]
    if crop.size == 0:
        return []

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    white_mask = (
        (hsv[:, :, 1] < 100) & (hsv[:, :, 2] > 120)
    ).astype(np.uint8) * 255
    variants = [
        gray,
        cv2.threshold(gray, 150, 255, cv2.THRESH_BINARY)[1],
        cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY)[1],
        cv2.threshold(gray, 210, 255, cv2.THRESH_BINARY)[1],
        cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY, 31, 5
        ),
        white_mask,
    ]

    candidates: list[tuple[str, int]] = []
    for processed in variants:
        enlarged = cv2.resize(
            processed, None, fx=10, fy=10, interpolation=cv2.INTER_CUBIC
        )
        for psm, weight in ((8, 3), (13, 3), (10, 2), (7, 1)):
            text = pytesseract.image_to_string(
                enlarged,
                config=f"--psm {psm} -c tessedit_char_whitelist=0123456789DNF",
            ).strip().upper()
            for match in re.finditer(r"DNF|\b\d{1,2}\b", text):
                candidates.append((match.group(0), weight))
    return candidates


def _read_position_crop(image: np.ndarray, anchors: dict[str, float], center_y: float) -> str:
    candidates = _position_crop_candidates(image, anchors, center_y)
    if not candidates:
        return ""
    counts: dict[str, int] = {}
    for value, weight in candidates:
        counts[value] = counts.get(value, 0) + weight
    return max(counts.items(), key=lambda item: (item[1], 1 if item[0] == "DNF" else 0))[0]


def _repair_displayed_positions(
    image: np.ndarray,
    rows: list[dict[str, str]],
    row_clusters: list[tuple[float, list[_OCRToken], str]],
    anchors: dict[str, float],
) -> None:
    """Reconcile OCR position candidates using the screenshot's own row order.

    When OCR damages a single glyph (e.g. 9→3), use neighboring positions that
    were actually read from the screenshot to bridge the missing value. This
    never uses the roster or a fixed driver count.
    """
    if not rows or "pos" not in anchors or "name" not in anchors:
        return

    candidate_sets: list[dict[str, int]] = []
    for row, (center_y, _, _) in zip(rows, row_clusters):
        current = str(row.get("pos", "")).strip().upper()
        # Whole-image OCR is the primary source. The expensive cell OCR is
        # only a recovery path for rows whose position is actually missing.
        candidates = [] if current else _position_crop_candidates(image, anchors, center_y)
        if current:
            candidates.append((current, 1))
        scores: dict[str, int] = {}
        for value, weight in candidates:
            if value == "DNF" or re.fullmatch(r"\d{1,2}", value):
                scores[value] = scores.get(value, 0) + weight
        candidate_sets.append(scores)

    # Preserve explicit DNF where the screenshot actually exposes it.
    for index, scores in enumerate(candidate_sets):
        if "DNF" in scores and scores["DNF"] >= 4:
            rows[index]["pos"] = "DNF"

    numeric = [
        sorted(
            (int(value), score)
            for value, score in scores.items()
            if value != "DNF"
        )
        for scores in candidate_sets
    ]

    # Add only screenshot-derived bridge candidates: if two OCR-visible
    # positions bracket exactly one/more missing row positions, fill the gap.
    observed: list[tuple[int, int]] = []
    for index, candidates in enumerate(numeric):
        # Keep every reasonably confident OCR candidate as an anchor. A single
        # glyph can be misread with slightly higher confidence (e.g. 12→2),
        # while the correct multi-digit candidate is still present.
        seen_values: set[int] = set()
        for value, confidence in candidates:
            if confidence < 3 or value in seen_values:
                continue
            seen_values.add(value)
            observed.append((index, value))

    for left_index, left_value in observed:
        for right_index, right_value in observed:
            span = right_index - left_index
            if span <= 0 or right_value - left_value != span:
                continue
            for offset in range(1, span):
                target = left_index + offset
                derived = left_value + offset
                numeric[target].append((derived, 100))
                candidate_sets[target][str(derived)] = 100

    # Prefer the candidate closest to the position implied by adjacent
    # screenshot-derived rows, while still honoring OCR confidence.
    for index, candidates in enumerate(numeric):
        if not candidates:
            continue
        previous = next(
            (int(rows[j].get("pos")) for j in range(index - 1, -1, -1)
             if str(rows[j].get("pos", "")).isdigit()),
            None,
        )
        following = next(
            (int(rows[j].get("pos")) for j in range(index + 1, len(rows))
             if str(rows[j].get("pos", "")).isdigit()),
            None,
        )
        scored = []
        for value, confidence in candidates:
            continuity = 0
            if previous is not None:
                continuity += 40 if value == previous + 1 else -abs(value - (previous + 1)) * 8
            if following is not None:
                continuity += 40 if value == following - 1 else -abs(value - (following - 1)) * 8
            scored.append((confidence + continuity, confidence, value))
        _, _, chosen = max(scored, key=lambda item: (item[0], item[1], -item[2]))
        rows[index]["pos"] = str(chosen)

def _extract_position(
    row_tokens: list[_OCRToken],
    anchors: dict[str, float],
    image: np.ndarray | None = None,
    center_y: float | None = None,
) -> str:
    if "pos" in anchors and "name" in anchors:
        right = (anchors["pos"] + anchors["name"]) / 2
        candidates = []
        for token in row_tokens:
            if token.x > right + 30:
                continue
            cleaned = re.sub(r"[^0-9A-Za-z]", "", token.text).upper()
            if re.fullmatch(r"\d{1,2}", cleaned) or cleaned == "DNF":
                candidates.append((token.confidence, cleaned))
        if candidates:
            return max(candidates, key=lambda item: item[0])[1]

        # The result position is visibly present in the screenshot, but this
        # column can be missed by whole-image OCR. Retry only the screenshot
        # cell bounded by the detected Pos/Name anchors; never invent a row or
        # position from the roster/order.
        if image is not None and center_y is not None:
            return _read_position_crop(image, anchors, center_y)

    # If only a Pos anchor survived OCR, use the nearest numeric token in that
    # detected column rather than requiring the Name header as a hard gate.
    if "pos" in anchors:
        candidates = []
        for token in row_tokens:
            if abs((token.x + token.width / 2) - anchors["pos"]) > 90:
                continue
            cleaned = re.sub(r"[^0-9A-Za-z]", "", token.text).upper()
            if re.fullmatch(r"\d{1,2}", cleaned) or cleaned == "DNF":
                candidates.append((token.confidence, cleaned))
        if candidates:
            return max(candidates, key=lambda item: item[0])[1]
    return ""


def _extract_driver_number(row_tokens: list[_OCRToken], anchors: dict[str, float]) -> str:
    if "pos" not in anchors or "name" not in anchors:
        return ""
    left = (anchors["pos"] + anchors["name"]) / 2
    right = anchors["name"] + 115
    candidates = []
    for token in row_tokens:
        if not (left <= token.x <= right):
            continue
        cleaned = re.sub(r"[^0-9]", "", token.text)
        if re.fullmatch(r"\d{1,3}", cleaned):
            candidates.append((token.confidence, cleaned))
    return max(candidates, default=("", ""), key=lambda item: item[0])[1] if candidates else ""


def _extract_driver(
    row_tokens: list[_OCRToken],
    anchors: dict[str, float],
    known_drivers: list[str],
) -> str:
    # The screenshot is the source of truth. First collect the visible Name
    # cell, then use the roster only to canonicalize/validate that OCR text.
    # Never return an empty driver merely because fuzzy roster matching failed.
    if "name" not in anchors:
        return ""

    left = (
        (anchors["pos"] + anchors["name"]) / 2
        if "pos" in anchors
        else anchors["name"] + 25
    )
    right = anchors.get("team", left + 700) - 75

    name_tokens = _row_tokens_text(row_tokens, left, right)
    name_tokens = [
        token for token in name_tokens
        if not re.fullmatch(r"[+\-]?\d+(?:[.,]\d+)?", token.text)
        and not (
            len(re.sub(r"[^A-Za-z]", "", token.text)) <= 2
            and token.confidence < 75
        )
    ]
    raw_name = _tokens_to_text(name_tokens)

    if known_drivers:
        matches = _known_phrase_matches(
            row_tokens,
            known_drivers,
            x_min=left,
            x_max=right,
            threshold=0.70,
        )
        if matches:
            matches.sort(
                key=lambda item: (item[0], len(_token_norm(item[1]))),
                reverse=True,
            )
            return matches[0][1]

        canonical = _canonicalize(raw_name, known_drivers, threshold=0.70)
        if canonical:
            return canonical

    return raw_name


def _extract_team(
    row_tokens: list[_OCRToken],
    anchors: dict[str, float],
    known_teams: list[str],
) -> str:
    if "team" not in anchors:
        return ""
    next_anchor = min(
        [x for key, x in anchors.items() if key in {"grid", "time", "gap", "stops"} and x > anchors["team"]]
        or [10**9]
    )
    left = max(0.0, anchors["team"] - 75)
    right = next_anchor - 35
    if known_teams:
        matches = _known_phrase_matches(
            row_tokens,
            known_teams,
            x_min=left,
            x_max=right,
            threshold=0.68,
        )
        if matches:
            matches.sort(key=lambda item: (item[0], len(_token_norm(item[1]))), reverse=True)
            return matches[0][1]
    return _tokens_to_text(_row_tokens_text(row_tokens, left, right))


def _extract_grid(row_tokens: list[_OCRToken], anchors: dict[str, float]) -> str:
    if "grid" not in anchors:
        return ""
    candidates = []
    for token in row_tokens:
        if abs(token.x - anchors["grid"]) > 115:
            continue
        cleaned = re.sub(r"[^0-9]", "", token.text)
        if re.fullmatch(r"\d{1,2}", cleaned):
            candidates.append((token.confidence, cleaned))
    return max(candidates, default=("", ""), key=lambda item: item[0])[1] if candidates else ""


def _extract_time_gap(
    row_tokens: list[_OCRToken],
    anchors: dict[str, float],
) -> tuple[str, str]:
    time_tokens: list[_OCRToken] = []
    gap_tokens: list[_OCRToken] = []
    if "time" in anchors:
        time_left = anchors["time"] - 150
        time_right = (
            (anchors["gap"] + anchors["time"]) / 2
            if "gap" in anchors
            else anchors["time"] + 180
        )
        time_tokens = _row_tokens_text(row_tokens, time_left, time_right)
    if "gap" in anchors:
        gap_left = (
            (anchors["time"] + anchors["gap"]) / 2
            if "time" in anchors
            else anchors["gap"] - 160
        )
        gap_right = (
            (anchors["stops"] + anchors["gap"]) / 2
            if "stops" in anchors
            else anchors["gap"] + 170
        )
        gap_tokens = _row_tokens_text(row_tokens, gap_left, gap_right)

    raw_time = _tokens_to_text(time_tokens)
    raw_gap = _tokens_to_text(gap_tokens)
    return raw_time, raw_gap


def _infer_anchors_from_rows(
    row_clusters: list[tuple[float, list[_OCRToken], str]],
    known_teams: list[str],
    image_width: int,
) -> dict[str, float]:
    """Fallback column inference from repeated OCR x positions, not table geometry."""
    anchors: dict[str, float] = {}
    driver_x: list[float] = []
    team_x: list[float] = []
    time_x: list[float] = []
    gap_x: list[float] = []
    pos_x: list[float] = []

    for _, row, _ in row_clusters:
        for token in row:
            normalized = _token_norm(token.text)
            if re.search(r"\d{1,2}:\d{2}", token.text):
                time_x.append(token.x + token.width / 2)
            if re.search(r"^\+?\d+[.,]\d{3}$", token.text):
                gap_x.append(token.x + token.width / 2)
            if re.fullmatch(r"\d{1,2}", re.sub(r"[^0-9]", "", token.text)):
                x = token.x + token.width / 2
                if x < image_width * 0.15:
                    pos_x.append(x)
            if known_teams and any(
                difflib.SequenceMatcher(None, normalized, _token_norm(team)).ratio() >= 0.78
                for team in known_teams
            ):
                team_x.append(token.x + token.width / 2)

    if pos_x:
        anchors["pos"] = float(np.median(pos_x))
    if driver_x:
        anchors["name"] = float(np.median(driver_x))
    else:
        # Driver names are normally the strongest multi-token text block
        # between the position/number area and the team area.
        candidate_x = [
            token.x + token.width / 2
            for _, row, label in row_clusters
            for token in row
            if token.x > image_width * 0.12 and token.x < image_width * 0.38
            and not re.search(r"\d", token.text)
        ]
        if candidate_x:
            anchors["name"] = float(np.median(candidate_x))
    if team_x:
        anchors["team"] = float(np.median(team_x))
    if time_x:
        anchors["time"] = float(np.median(time_x))
    if gap_x:
        anchors["gap"] = float(np.median(gap_x))
    if "gap" in anchors:
        anchors["stops"] = min(float(image_width * 0.93), anchors["gap"] + image_width * 0.10)
    return anchors


def _classify_marker(image: np.ndarray, center_x: int, center_y: int) -> str | None:
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    yy, xx = np.ogrid[:image.shape[0], :image.shape[1]]
    radius = (xx - center_x) ** 2 + (yy - center_y) ** 2
    mask = (radius >= 5 ** 2) & (radius <= 10 ** 2)
    pixels = hsv[mask]
    if len(pixels) == 0:
        return None

    hue = pixels[:, 0]
    saturation = pixels[:, 1]
    value = pixels[:, 2]
    counts = {
        "R": int(np.sum(((hue < 10) | (hue > 170)) & (saturation > 100) & (value > 100))),
        "Y": int(np.sum((hue >= 10) & (hue < 48) & (saturation > 45) & (value > 100))),
        "G": int(np.sum((hue >= 40) & (hue < 90) & (saturation > 80) & (value > 80))),
        "B": int(np.sum((hue >= 90) & (hue < 140) & (saturation > 80) & (value > 80))),
        "W": int(np.sum((saturation < 70) & (value > 160))),
    }
    code, strength = max(counts.items(), key=lambda item: item[1])
    return TYRE_NAMES[code] if strength >= 5 else None


def _classify_tyres(
    image: np.ndarray,
    y1: int,
    y2: int,
    x_range: tuple[int, int] | None = None,
) -> list[str]:
    """Read the colored tyre markers in the screenshot; they are not pit stops."""
    x1, x2 = x_range or (int(image.shape[1] * 0.86), int(image.shape[1] * 0.99))
    crop = image[y1:y2, max(0, x1):min(image.shape[1], x2)]
    if crop.size == 0:
        return []

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    masks = {
        "R": (((hue < 12) | (hue > 168)) & (sat > 65) & (val > 90)),
        "Y": ((hue >= 8) & (hue < 52) & (sat > 35) & (val > 90)),
        "G": ((hue >= 38) & (hue < 95) & (sat > 55) & (val > 75)),
        "B": ((hue >= 90) & (hue < 145) & (sat > 55) & (val > 75)),
        "W": ((sat < 85) & (val > 165)),
    }

    detections: list[tuple[float, float, str, int]] = []
    for code, raw_mask in masks.items():
        mask = raw_mask.astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
        count, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
        for label in range(1, count):
            area = int(stats[label, cv2.CC_STAT_AREA])
            width = int(stats[label, cv2.CC_STAT_WIDTH])
            height = int(stats[label, cv2.CC_STAT_HEIGHT])
            if area < 30 or width < 8 or height < 8:
                continue
            if width > max(32, crop.shape[1] // 3) or height > max(32, crop.shape[0] - 1):
                continue
            aspect = width / max(height, 1)
            if aspect < 0.55 or aspect > 1.8:
                continue
            cx, cy = centroids[label]
            detections.append((float(cx), float(cy), code, area))

    if not detections:
        return []

    priority = {"Y": 5, "R": 4, "G": 3, "B": 2, "W": 1}
    merged: list[tuple[float, float, str, int]] = []
    for detection in sorted(detections, key=lambda item: (item[0], -item[3])):
        cx, cy, code, area = detection
        match_index = None
        for index, (mx, my, _, _) in enumerate(merged):
            if (
                abs(cx - mx) <= max(5, crop.shape[1] * 0.018)
                and abs(cy - my) <= max(6, crop.shape[0] * 0.45)
            ):
                match_index = index
                break
        if match_index is None:
            merged.append(detection)
        elif priority.get(code, 0) > priority.get(merged[match_index][2], 0):
            merged[match_index] = detection

    return [
        TYRE_NAMES[code]
        for _, _, code, _ in sorted(merged, key=lambda item: item[0])
    ]



def _parse_header(
    image: np.ndarray,
    known_drivers: Iterable[str] | None = None,
    first_line_y: int | None = None,
) -> tuple[str, str, str, str, str, str]:
    h, w = image.shape[:2]
    table_y = first_line_y if first_line_y is not None else int(h * 0.70)
    header = image[:max(1, table_y - 2), :]

    gray = cv2.cvtColor(header, cv2.COLOR_BGR2GRAY)
    variants = [header]
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    variants.extend([binary, cv2.bitwise_not(binary)])
    anchors: dict[str, tuple[int, int, int, int]] = {}

    for variant in variants:
        data = pytesseract.image_to_data(
            cv2.resize(variant, None, fx=5, fy=5, interpolation=cv2.INTER_CUBIC),
            config="--psm 11",
            output_type=pytesseract.Output.DICT,
        )
        for i, raw in enumerate(data.get("text", [])):
            token = re.sub(r"[^a-z]", "", raw.casefold())
            if not token:
                continue
            try:
                conf = float(data["conf"][i])
            except (TypeError, ValueError):
                conf = -1
            if conf < 10:
                continue
            x = int(float(data["left"][i]) / 5)
            y = int(float(data["top"][i]) / 5)
            ww = int(float(data["width"][i]) / 5)
            hh = int(float(data["height"][i]) / 5)
            if token in {"fastest", "lap"} and "fast" not in anchors:
                anchors["fast"] = (x, y, ww, hh)
            elif token == "pole" and "pole" not in anchors:
                anchors["pole"] = (x, y, ww, hh)
            elif token == "driver" and "dotd" not in anchors:
                anchors["dotd"] = (x, y, ww, hh)

    def crop_from_anchor(anchor_key: str) -> np.ndarray:
        if anchor_key not in anchors:
            return np.empty((0, 0, 3), dtype=np.uint8)
        x, y, ww, hh = anchors[anchor_key]
        next_x = w
        for key, (ox, _, _, _) in anchors.items():
            if key != anchor_key and ox > x:
                next_x = min(next_x, ox - 4)
        right = max(x + ww + 8, next_x)
        bottom = min(table_y, y + max(100, int(h * 0.12)))
        return image[max(0, y):bottom, max(0, x - 6):min(w, right)]

    def extract_driver(anchor_key: str) -> str:
        crop = crop_from_anchor(anchor_key)
        if crop.size == 0:
            return ""
        text = _ocr(crop, psm=6, scale=5)
        text = re.sub(r"(?i)^.*?fastest\s+lap\s*:?-?\s*", "", text).strip()
        text = re.sub(r"(?i)^.*?pole\s*:?-?\s*", "", text).strip()
        text = re.sub(r"(?i)^.*?driver\s+of\s+the\s+day\s*:?-?\s*", "", text).strip()
        text = re.sub(r"\d+:\d{2}(?::\d{2})?[,:.]\d{3}.*$", "", text).strip(" :-|")
        return _canonicalize(text, known_drivers)

    def extract_time(anchor_key: str) -> str:
        crop = crop_from_anchor(anchor_key)
        if crop.size == 0:
            return ""
        text = _ocr(crop, psm=6, scale=6, whitelist="0123456789:,.")
        return _normalize_time(text)

    circuit_crop = header[:max(1, int(table_y * 0.35)), :max(1, int(w * 0.55))]
    circuit_text = _ocr(circuit_crop, psm=6, scale=5)
    circuit = circuit_text.splitlines()[0].strip() if circuit_text else ""

    fast_driver = extract_driver("fast")
    pole_driver = extract_driver("pole")
    dotd = extract_driver("dotd")
    fast_time = extract_time("fast")
    pole_time = extract_time("pole")

    return circuit, fast_driver, fast_time, pole_driver, pole_time, dotd





def parse_race_image(
    image_bytes: bytes,
    known_drivers: Iterable[str] | None = None,
    known_teams: Iterable[str] | None = None,
    session_type: str = "RACE",
) -> ParsedRace:
    """Parse result screenshots from OCR content + spatial relationships only."""
    image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ScreenshotParseError("decode", "gambar tidak bisa dibaca.")

    session_type = str(session_type or "RACE").upper()
    if session_type not in {"RACE", "SPRINT", "QUALIFICATION"}:
        raise ScreenshotParseError("session", f"session type tidak didukung: {session_type}")

    drivers = sorted(
        {str(value).strip() for value in (known_drivers or []) if str(value).strip()},
        key=str.casefold,
    )
    teams = sorted(
        {str(value).strip() for value in (known_teams or []) if str(value).strip()},
        key=str.casefold,
    )

    try:
        tokens = _ocr_tokens(image)
    except Exception as exc:
        raise ScreenshotParseError("ocr", f"image_to_data gagal: {type(exc).__name__}: {exc}") from exc
    if not tokens:
        raise ScreenshotParseError("ocr", "tidak ada token OCR yang terbaca.")

    h, w = image.shape[:2]
    anchors, header_y = _find_header_anchors(tokens, h)

    try:
        row_clusters = _cluster_result_rows(
            tokens,
            header_y,
            drivers,
            anchors,
            h,
        )
    except Exception as exc:
        raise ScreenshotParseError(
            "rows",
            f"gagal membentuk row dari token OCR: {type(exc).__name__}: {exc}",
        ) from exc

    # Header OCR is helpful but never a hard dependency. If the screenshot's
    # header is damaged, infer missing x anchors from the repeated result rows.
    if row_clusters:
        inferred = _infer_anchors_from_rows(row_clusters, teams, w)
        for key, value in inferred.items():
            anchors.setdefault(key, value)

    if not row_clusters:
        raise ScreenshotParseError(
            "rows",
            "tidak ditemukan row hasil dari OCR; tidak ada data yang diisi dari roster.",
        )

    # A result screenshot must expose at least the position/name/team area or
    # enough OCR evidence to infer it. Never fall back to fixed table coordinates.
    if "name" not in anchors and not drivers:
        raise ScreenshotParseError(
            "columns",
            "kolom Name tidak terbaca dan roster driver tidak tersedia untuk identity matching.",
        )

    row_warnings: list[str] = []
    rows: list[dict[str, str]] = []
    time_candidates_by_row: list[list[tuple[str, int]]] = []
    gap_candidates_by_row: list[list[tuple[float, int]]] = []

    for row_index, (center_y, row_tokens, matched_driver) in enumerate(row_clusters):
        row_tokens = sorted(row_tokens, key=lambda item: item.x)

        raw_pos = _extract_position(row_tokens, anchors, image=image, center_y=center_y)
        raw_number = _extract_driver_number(row_tokens, anchors)

        driver = matched_driver or _extract_driver(row_tokens, anchors, drivers)
        if not driver and "name" in anchors and "team" in anchors:
            name_crop = image[
                max(0, int(center_y - 42)):min(h, int(center_y + 42)),
                max(0, int(anchors["name"] + 30)):min(w, int(anchors["team"] - 35)),
            ]
            if name_crop.size:
                for psm in (7, 13):
                    raw_name = _ocr(name_crop, psm=psm, scale=4, adaptive=(psm == 13))
                    driver = _canonicalize(raw_name, drivers, threshold=0.70)
                    if driver:
                        break

        team = _extract_team(row_tokens, anchors, teams)
        if not team and "team" in anchors:
            next_anchor = min(
                [x for key, x in anchors.items() if key in {"grid", "time", "gap", "stops"} and x > anchors["team"]]
                or [w]
            )
            team_crop = image[
                max(0, int(center_y - 42)):min(h, int(center_y + 42)),
                max(0, int(anchors["team"] - 75)):min(w, int(next_anchor - 30)),
            ]
            if team_crop.size:
                for psm in (7, 6):
                    raw_team = _ocr(team_crop, psm=psm, scale=4, adaptive=(psm == 7))
                    team = _canonicalize(raw_team, teams, threshold=0.68) if teams else re.sub(
                        r"\s+", " ", raw_team
                    ).strip()
                    if team:
                        break

        grid = _extract_grid(row_tokens, anchors)
        raw_time, raw_gap = _extract_time_gap(row_tokens, anchors)
        time_candidates: list[tuple[str, int]] = []
        parsed_gap_candidates: list[tuple[float, int]] = []

        normalized_from_tokens = _normalize_time(raw_time)
        if normalized_from_tokens:
            time_candidates = [(normalized_from_tokens, 3)]

        # Token OCR is primary. Crop OCR is only a targeted recovery for a
        # visibly present time that token OCR failed to normalize.
        if not time_candidates and "time" in anchors:
            time_crop = image[
                max(0, int(center_y - 42)):min(h, int(center_y + 42)),
                max(0, int(anchors["time"] - 160)):min(
                    w,
                    int(anchors.get("gap", anchors["time"] + 180) - 70),
                ),
            ]
            # _read_time_candidates already returns (normalized, weight).
            # Do not wrap those tuples again; doing so makes raw_time itself a
            # tuple and crashes _normalize_time with "tuple has no strip".
            time_candidates = _read_time_candidates(time_crop)
            if time_candidates:
                raw_time = time_candidates[0][0]

        normalized_gap_from_tokens = _normalize_gap(raw_gap)
        if normalized_gap_from_tokens and "Laps" not in normalized_gap_from_tokens:
            match = re.search(r"(\d+(?:\.\d{3})?)", normalized_gap_from_tokens)
            if match:
                parsed_gap_candidates.append((float(match.group(1)), 3))

        # One full-row OCR retry catches split/duplicated time digits and the
        # DNF "+21 Laps" form without assuming a fixed row layout.
        if not time_candidates or not normalized_gap_from_tokens:
            full_row = _ocr(
                image[
                    max(0, int(center_y - 42)):min(h, int(center_y + 42)),
                    :,
                ],
                psm=6,
                scale=3,
            )
            time_match = re.search(
                r"\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3,4}",
                full_row,
            )
            if time_match and not time_candidates:
                normalized = _normalize_time(time_match.group(0))
                if normalized:
                    time_candidates = [(normalized, 8)]
                    raw_time = normalized

            after_time = full_row[time_match.end():] if time_match else full_row
            gap_match = re.search(
                r"(?:\+\s*)?(\d+)[.,](\d{3})(?:\s*Laps?)?",
                after_time,
                re.I,
            )
            if gap_match and not parsed_gap_candidates:
                gap_value = float(f"{gap_match.group(1)}.{gap_match.group(2)}")
                raw_gap = f"+{gap_value:.3f}"
                parsed_gap_candidates.append((gap_value, 8))

            if re.search(r"\+\s*\d+\s*Laps?", full_row, re.I):
                laps_match = re.search(r"\+\s*(\d+)\s*Laps?", full_row, re.I)
                if laps_match:
                    raw_gap = f"+{laps_match.group(1)} Laps"

        # If gap token OCR is missing, do one narrow crop retry.
        if not raw_gap and "gap" in anchors:
            gap_crop = image[
                max(0, int(center_y - 42)):min(h, int(center_y + 42)),
                max(0, int(anchors["gap"] - 130)):min(
                    w,
                    int(anchors.get("stops", anchors["gap"] + 160) - 35),
                ),
            ]
            gap_candidates = _read_gap_candidates(gap_crop)
            if gap_candidates:
                raw_gap = gap_candidates[0]
                parsed_gap_candidates = []
                for value in gap_candidates:
                    match = re.search(r"(\d+(?:\.\d{3})?)", value)
                    if match and "Laps" not in value:
                        parsed_gap_candidates.append((float(match.group(1)), 2))

        gap_candidates_by_row.append(parsed_gap_candidates)

        normalized_gap = _normalize_gap(raw_gap)
        normalized_time = _normalize_time(raw_time)

        # FGC's leader row uses a visual placeholder in Gap; normalize that
        # placeholder to zero. This is derived from the screenshot's first row,
        # not from a synthetic row position.
        if not normalized_gap and row_index == 0:
            normalized_gap = "+0.000"
        elif row_index == 0 and re.fullmatch(r"\+\s*[-_:]+", str(raw_gap).strip()):
            normalized_gap = "+0.000"

        status = "DNF" if (
            str(raw_pos).upper() == "DNF"
            or re.search(r"\bDNF\b|\bLaps?\b", f"{raw_time} {raw_gap}", re.I)
        ) else "FINISHED"

        if status == "DNF":
            pos = raw_pos if raw_pos else "DNF"
            final_time = _normalize_gap(raw_time) if raw_time else ""
            final_gap = _normalize_gap(raw_gap) if raw_gap else ""
        else:
            pos = raw_pos
            final_time = normalized_time
            final_gap = normalized_gap

        tyres = ""
        if session_type in {"RACE", "SPRINT", "QUALIFICATION"}:
            if "stops" in anchors:
                tyre_range = (
                    max(0, int(anchors["stops"] - 75)),
                    w,
                )
            elif "gap" in anchors:
                tyre_range = (
                    min(w, int(anchors["gap"] + 35)),
                    w,
                )
            else:
                tyre_range = (int(w * 0.84), w)
            tyre_values = _classify_tyres(
                image,
                max(0, int(center_y - 48)),
                min(h, int(center_y + 48)),
                tyre_range,
            )
            tyres = ", ".join(tyre_values)

        if not pos:
            row_warnings.append(f"Baris {row_index + 1}: posisi hasil tidak terbaca.")
        if not driver:
            row_warnings.append(f"Baris {row_index + 1}: nama driver tidak terbaca.")
        if not team:
            row_warnings.append(f"Baris {row_index + 1}: team tidak terbaca.")
        if status == "FINISHED" and not final_time:
            row_warnings.append(f"Baris {row_index + 1}: waktu finish tidak terbaca.")
        if session_type in {"RACE", "SPRINT"} and not tyres:
            row_warnings.append(f"Baris {row_index + 1}: tyre tidak terbaca.")

        rows.append({
            "pos": pos,
            "driver_number": raw_number,
            "driver": driver,
            "team": team,
            "grid": grid,
            "time": final_time,
            "gap": final_gap,
            "status": status,
            "tyres": tyres,
        })
        time_candidates_by_row.append(time_candidates)

    _repair_displayed_positions(image, rows, row_clusters, anchors)
    # Position OCR may succeed during the repair pass. Rebuild only the
    # position warnings so a repaired screenshot does not remain flagged.
    row_warnings = [warning for warning in row_warnings if "posisi hasil tidak terbaca" not in warning]
    for row_index, row in enumerate(rows):
        if not str(row.get("pos", "")).strip():
            row_warnings.append(f"Baris {row_index + 1}: posisi hasil tidak terbaca.")

    if session_type in {"RACE", "SPRINT"}:
        _cohere_result_times(rows, time_candidates_by_row)
        _reconcile_race_times_and_gaps(rows, gap_candidates_by_row)

    if session_type == "RACE":
        circuit, fast_driver, fast_time, pole_driver, pole_time, dotd = _parse_header(
            image,
            drivers,
            header_y and int(header_y),
        )
    else:
        circuit, fast_driver, fast_time, pole_driver, pole_time, dotd = "", "", "", "", "", ""

    warnings: list[str] = []
    if not rows:
        warnings.append("Tidak ada baris hasil yang berhasil dibaca dari gambar.")

    if session_type == "RACE":
        if not circuit:
            warnings.append("Nama race/circuit tidak terbaca.")
        if not fast_driver or not fast_time:
            warnings.append("Fastest Lap tidak terbaca lengkap.")
        if not pole_driver or not pole_time:
            warnings.append("Pole tidak terbaca lengkap.")
        if not dotd:
            warnings.append("Driver of the Day tidak terbaca.")

    warnings.extend(row_warnings)

    parsed_drivers = [row["driver"] for row in rows if row["driver"]]
    if len(parsed_drivers) != len(rows):
        warnings.append("Ada driver yang belum berhasil dicocokkan ke roster — gunakan Edit Driver.")
    if len(set(name.casefold() for name in parsed_drivers)) != len(parsed_drivers):
        warnings.append("Ada nama driver duplikat hasil OCR — periksa dengan Edit Driver.")

    if drivers:
        roster_keys = {name.casefold() for name in drivers}
        parsed_keys = {name.casefold() for name in parsed_drivers}
        if len(rows) != len(roster_keys):
            warnings.append(
                f"Jumlah row screenshot {len(rows)} berbeda dari roster {len(roster_keys)}; "
                "parser tetap mengikuti jumlah row yang terlihat di screenshot."
            )
        missing = sorted(roster_keys - parsed_keys)
        extra = sorted(parsed_keys - roster_keys)
        if missing:
            warnings.append("Driver roster yang belum terbaca: " + ", ".join(missing[:8]) + ".")
        if extra:
            warnings.append("Driver di luar roster event: " + ", ".join(extra[:8]) + ".")

    return ParsedRace(
        circuit=circuit,
        fastest_lap_driver=fast_driver,
        fastest_lap_time=fast_time,
        pole_driver=pole_driver,
        pole_time=pole_time,
        driver_of_the_day=dotd,
        results=rows,
        warnings=warnings,
    )
