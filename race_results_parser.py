from __future__ import annotations

import io
import re
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np
import pytesseract
from PIL import Image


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
    processed = cv2.resize(processed, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    config = f"--psm {psm}"
    if whitelist:
        config += f" -c tessedit_char_whitelist={whitelist}"
    return pytesseract.image_to_string(processed, config=config).strip()


def _normalize_time(value: str) -> str:
    value = value.strip().replace(",", ".").replace(" ", "")
    m = re.search(r"(\d{1,2}):(\d{2})\.(\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)}.{m.group(3)}"
    m = re.search(r"(\d)(\d{2})\.(\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)}.{m.group(3)}"
    return value


def _clean_driver_name(raw: str) -> tuple[str, str]:
    raw = re.sub(r"\s+", " ", raw).strip()
    number_match = re.match(r"^\D*(\d{1,3})\s+", raw)
    driver_number = number_match.group(1) if number_match else ""
    if number_match:
        raw = raw[number_match.end():]

    # Remove the flag OCR artefacts that frequently appear before the name.
    raw = re.sub(r"^[^A-Za-z]+", "", raw)
    tokens = raw.split()
    if len(tokens) >= 3 and len(tokens[0]) <= 3:
        raw = " ".join(tokens[1:])
    raw = re.sub(r"[^A-Za-zÀ-ÿ' -]", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw, driver_number


def _detect_row_lines(image: np.ndarray) -> list[int]:
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    red = cv2.inRange(hsv, (0, 100, 80), (10, 255, 255))
    strength = red.sum(axis=1)
    candidates = np.where(strength > 100000)[0]
    groups: list[list[int]] = []
    for y in candidates:
        if not groups or y > groups[-1][-1] + 1:
            groups.append([int(y)])
        else:
            groups[-1].append(int(y))
    lines = [int(round(sum(group) / len(group))) for group in groups if group]
    return [y for y in lines if y > image.shape[0] * 0.14]


def _crop_norm(image: np.ndarray, x1: float, y1: float, x2: float, y2: float) -> np.ndarray:
    h, w = image.shape[:2]
    return image[
        max(0, int(h * y1)):min(h, int(h * y2)),
        max(0, int(w * x1)):min(w, int(w * x2)),
    ]


def _classify_tyre(crop: np.ndarray) -> list[str]:
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    masks = {
        "R": ((hsv[:, :, 0] < 10) | (hsv[:, :, 0] > 170)) & (hsv[:, :, 1] > 100) & (hsv[:, :, 2] > 100),
        "Y": (hsv[:, :, 0] >= 15) & (hsv[:, :, 0] < 40) & (hsv[:, :, 1] > 100) & (hsv[:, :, 2] > 100),
        "G": (hsv[:, :, 0] >= 40) & (hsv[:, :, 0] < 90) & (hsv[:, :, 1] > 100) & (hsv[:, :, 2] > 80),
        "B": (hsv[:, :, 0] >= 90) & (hsv[:, :, 0] < 140) & (hsv[:, :, 1] > 100) & (hsv[:, :, 2] > 80),
        "W": (hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 180),
    }

    # Connected components let us detect each circular tyre marker independently.
    active = np.zeros(hsv.shape[:2], dtype=np.uint8)
    for mask in masks.values():
        active[mask] = 255
    n, labels, stats, centers = cv2.connectedComponentsWithStats(active)
    components: list[tuple[float, str, int]] = []

    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        width = int(stats[i, cv2.CC_STAT_WIDTH])
        height = int(stats[i, cv2.CC_STAT_HEIGHT])
        if area < 40 or width < 8 or height < 8:
            continue
        x = float(centers[i][0])
        y = float(centers[i][1])
        if not (8 <= x <= crop.shape[1] - 8 and 5 <= y <= crop.shape[0] - 5):
            continue

        pixels = hsv[labels == i]
        if pixels.size == 0:
            continue
        hvals = pixels[:, 0]
        svals = pixels[:, 1]
        vvals = pixels[:, 2]

        if np.mean(svals < 40) > 0.7 and np.mean(vvals > 180) > 0.7:
            code = "W"
        else:
            sat = svals > 100
            hue = float(np.median(hvals[sat])) if np.any(sat) else 0.0
            if hue < 10 or hue > 170:
                code = "R"
            elif 15 <= hue < 40:
                code = "Y"
            elif 40 <= hue < 90:
                code = "G"
            elif 90 <= hue < 140:
                code = "B"
            else:
                continue
        components.append((x, code, area))

    # Multiple nested components belong to the same circle. Cluster by x.
    components.sort(key=lambda item: item[0])
    merged: list[tuple[float, str]] = []
    for x, code, _area in components:
        if merged and abs(x - merged[-1][0]) < 10:
            if code == "W" and merged[-1][1] != "W":
                continue
            merged[-1] = ((merged[-1][0] + x) / 2, merged[-1][1])
        else:
            merged.append((x, code))

    return [TYRE_NAMES[code] for _, code in merged[:4]]


def _parse_header(image: np.ndarray) -> tuple[str, str, str, str, str, str]:
    circuit_crop = image[int(image.shape[0] * 0.02):int(image.shape[0] * 0.075), int(image.shape[1] * 0.13):int(image.shape[1] * 0.27)]
    circuit = _ocr(circuit_crop, psm=7, scale=8, adaptive=True)

    fast_crop = image[int(image.shape[0] * 0.06):int(image.shape[0] * 0.115), int(image.shape[1] * 0.13):int(image.shape[1] * 0.34)]
    pole_crop = image[int(image.shape[0] * 0.06):int(image.shape[0] * 0.115), int(image.shape[1] * 0.34):int(image.shape[1] * 0.53)]
    dotd_crop = image[int(image.shape[0] * 0.06):int(image.shape[0] * 0.115), int(image.shape[1] * 0.53):int(image.shape[1] * 0.80)]

    fast_text = _ocr(fast_crop, psm=6, scale=5)
    pole_text = _ocr(pole_crop, psm=6, scale=5)
    dotd_text = _ocr(dotd_crop, psm=6, scale=5)

    fast_driver = re.sub(r"^.*?Fastest Lap:\s*", "", fast_text, flags=re.I | re.S).strip()
    pole_driver = re.sub(r"^.*?Pole:\s*", "", pole_text, flags=re.I | re.S).strip()
    dotd = re.sub(r"^.*?Driver of the Day[:\-]?\s*", "", dotd_text, flags=re.I | re.S).strip()

    # Header OCR can capture a tiny flag artifact before a driver name.
    fast_driver, _ = _clean_driver_name(fast_driver)
    pole_driver, _ = _clean_driver_name(pole_driver)

    fast_time_crop = image[int(image.shape[0] * 0.092):int(image.shape[0] * 0.118), int(image.shape[1] * 0.13):int(image.shape[1] * 0.34)]
    pole_time_crop = image[int(image.shape[0] * 0.092):int(image.shape[0] * 0.118), int(image.shape[1] * 0.34):int(image.shape[1] * 0.53)]
    fast_time = _normalize_time(_ocr(fast_time_crop, psm=7, whitelist="0123456789:.", scale=7))
    pole_time = _normalize_time(_ocr(pole_time_crop, psm=7, whitelist="0123456789:.", scale=7))

    return circuit, fast_driver, fast_time, pole_driver, pole_time, dotd


def parse_race_image(image_bytes: bytes) -> ParsedRace:
    image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Gambar tidak bisa dibaca.")

    lines = _detect_row_lines(image)
    if len(lines) < 20:
        raise ValueError("Format screenshot tidak dikenali: garis tabel hasil race tidak ditemukan.")

    # This parser targets the supplied race-result layout. Keep the normalized
    # column boundaries in one place so the format can be tuned without touching storage.
    h, w = image.shape[:2]
    rows: list[dict[str, str]] = []

    # The supplied layout has red separators between rows, but the final
    # separator is the image/table bottom border and is dark. Add it explicitly.
    boundaries = list(lines)
    if boundaries:
        step = int(np.median(np.diff(boundaries))) if len(boundaries) > 1 else int(h * 0.034)
        final_boundary = min(h - 5, boundaries[-1] + step)
        if final_boundary > boundaries[-1]:
            boundaries.append(final_boundary)

    for index in range(len(boundaries) - 1):
        y1 = boundaries[index] + 2
        y2 = boundaries[index + 1] - 2
        if y2 - y1 < 20:
            continue

        pos_crop = image[y1:y2, int(w * 0.045):int(w * 0.125)]
        name_crop = image[y1:y2, int(w * 0.125):int(w * 0.395)]
        team_crop = image[y1:y2, int(w * 0.395):int(w * 0.535)]
        grid_crop = image[y1:y2, int(w * 0.535):int(w * 0.64)]
        time_crop = image[y1:y2, int(w * 0.64):int(w * 0.77)]
        gap_crop = image[y1:y2, int(w * 0.77):int(w * 0.89)]
        tyre_crop = image[y1:y2, int(w * 0.885):int(w * 0.995)]

        pos = _ocr(pos_crop, psm=7, whitelist="0123456789DNF", scale=3)
        raw_name = _ocr(name_crop, psm=7, scale=3)
        driver, driver_number = _clean_driver_name(raw_name)
        team = _ocr(team_crop, psm=7, scale=3)
        grid = _ocr(grid_crop, psm=7, whitelist="0123456789", scale=3)
        time = _ocr(time_crop, psm=7, whitelist="0123456789:+-.Laps", scale=3)
        gap = _ocr(gap_crop, psm=7, whitelist="0123456789:+-.Laps", scale=3)

        status = "FINISHED"
        if pos.upper().startswith("DNF") or "LAPS" in time.upper():
            status = "DNF"
            pos = "DNF"

        if status == "DNF" and not time:
            time = gap

        tyres = ", ".join(_classify_tyre(tyre_crop))

        rows.append({
            "pos": pos,
            "driver_number": driver_number,
            "driver": driver,
            "team": team,
            "grid": grid,
            "time": time,
            "gap": gap,
            "status": status,
            "tyres": tyres,
        })

    circuit, fast_driver, fast_time, pole_driver, pole_time, dotd = _parse_header(image)

    warnings: list[str] = []
    if len(rows) != 24:
        warnings.append(f"Parser menemukan {len(rows)} baris, bukan 24.")
    if not circuit:
        warnings.append("Nama race/circuit tidak terbaca.")
    if not fast_driver or not fast_time:
        warnings.append("Fastest Lap tidak terbaca lengkap.")
    if not pole_driver or not pole_time:
        warnings.append("Pole tidak terbaca lengkap.")
    if not dotd:
        warnings.append("Driver of the Day tidak terbaca.")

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
