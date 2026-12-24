"""Reading a receipt photo on this server: amount, date and store name, for you to check.

The photo is cleaned up with Pillow (turned upright, grey, resized) and read by the
Tesseract program, run as a separate process with a time and memory limit. Nothing is
sent anywhere else, and nothing from the photo is stored by the scan itself.
"""
from __future__ import annotations

import datetime as dt
import io
import re
import resource
import shutil
import subprocess
import threading
from decimal import Decimal, InvalidOperation

MAX_PIXELS = 40_000_000          # a 48 MP phone photo is downscaled by the browser; refuse bombs
LONG_SIDE = 2200                 # enough detail for receipt text, quick to read
TIMEOUT_SECONDS = 25
MEMORY_BYTES = 1024 * 1024 * 1024
_slots = threading.BoundedSemaphore(2)   # at most two scans at once: reading is CPU-heavy


class ScanError(Exception):
    """Something the person can act on (shown as is)."""


def _program() -> str | None:
    return shutil.which("tesseract", path="/usr/bin:/usr/local/bin")


def available() -> bool:
    return _program() is not None


# ---------------------------------------------------------------- image → text

def prepare(data: bytes) -> bytes:
    """An upright, grey, sensibly sized PNG of the photo."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_PIXELS:
            raise ScanError("That photo is too large to read. Take it again at a normal size.")
        img = ImageOps.exif_transpose(img)
        img = ImageOps.grayscale(img)
    except ScanError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ScanError("That photo couldn't be opened. Try taking it again.") from exc
    scale = LONG_SIDE / max(img.size)
    if scale < 1 or scale > 1.6:
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
    img = ImageOps.autocontrast(img, cutoff=1)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _limits() -> None:            # runs in the child process before Tesseract starts
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))


def ocr(png: bytes) -> str:
    program = _program()
    if program is None:
        raise ScanError("Receipt reading isn't installed on this server.")
    if not _slots.acquire(timeout=30):
        raise ScanError("The server is busy reading other receipts. Try again in a moment.")
    try:
        # --psm 4: one column of lines of different sizes, which is how receipts are laid out.
        done = subprocess.run(  # noqa: S603 -- fixed arguments, no shell; the photo goes in on stdin
            [program, "stdin", "stdout", "--psm", "4", "-l", "eng"], input=png,
            capture_output=True, timeout=TIMEOUT_SECONDS, preexec_fn=_limits,
            env={"OMP_THREAD_LIMIT": "1", "PATH": "/usr/bin:/bin:/usr/local/bin"})
    except subprocess.TimeoutExpired as exc:
        raise ScanError("Reading that photo took too long. Try a closer, flatter photo.") from exc
    finally:
        _slots.release()
    if done.returncode != 0:
        raise ScanError("That photo couldn't be read. Try taking it again.")
    return done.stdout.decode("utf-8", errors="replace")


# ---------------------------------------------------------------- text → amount, date, store

_AMOUNT = re.compile(r"(?<![\d.,])\$?\s?(\d{1,3}(?:,\d{3})+|\d{1,6})\s?[.,]\s?(\d{2})(?![\d%])")
_TOTAL = re.compile(r"\b(grand\s*total|total\s*due|amount\s*due|balance\s*due|total|amount|due)\b", re.I)
_BEST_TOTAL = re.compile(r"grand\s*total|total\s*due|amount\s*due|balance\s*due", re.I)
_NOT_TOTAL = re.compile(r"sub\s*-?\s*total|total\s*(savings|saved|discount|items?|tax|qty)|change|cash|tend|"
                        r"you\s*saved|points|rewards", re.I)
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_SKIP_VENDOR = re.compile(r"welcome|receipt|thank|www\.|https?:|\.com|store\s*#|st#|tel|phone|cashier|"
                          r"order|invoice|save money|^\W*$", re.I)


def _amounts(line: str) -> list[Decimal]:
    out = []
    for whole, cents in _AMOUNT.findall(line):
        try:
            out.append(Decimal(f"{whole.replace(',', '')}.{cents}"))
        except InvalidOperation:
            continue
    return out


def find_amount(lines: list[str]) -> Decimal | None:
    best, totals, everything = [], [], []
    for line in lines:
        nums = _amounts(line)
        everything += nums
        if not nums or _NOT_TOTAL.search(line) or not _TOTAL.search(line):
            continue
        (best if _BEST_TOTAL.search(line) else totals).append(nums[-1])
    for group in (best, totals, everything):
        group = [n for n in group if Decimal("0") < n < Decimal("100000")]
        if group:
            return max(group)
    return None


def _valid(y: int, m: int, d: int, today: dt.date) -> dt.date | None:
    if y < 100:
        y += 2000
    try:
        date = dt.date(y, m, d)
    except ValueError:
        return None
    return date if today - dt.timedelta(days=730) <= date <= today + dt.timedelta(days=1) else None


def find_date(text: str, today: dt.date) -> dt.date | None:
    for m in re.finditer(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", text):
        if d := _valid(int(m[1]), int(m[2]), int(m[3]), today):
            return d
    for m in re.finditer(r"(?<!\d)(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})(?!\d)", text):
        if d := _valid(int(m[3]), int(m[1]), int(m[2]), today):        # US: month first
            return d
    mon = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
    for m in re.finditer(rf"\b{mon}\s+(\d{{1,2}}),?\s+(\d{{4}})", text, re.I):
        if d := _valid(int(m[3]), _MONTHS[m[1].lower()], int(m[2]), today):
            return d
    for m in re.finditer(rf"\b(\d{{1,2}})\s+{mon}\s+(\d{{4}})", text, re.I):
        if d := _valid(int(m[3]), _MONTHS[m[2].lower()], int(m[1]), today):
            return d
    return None


def find_vendor(lines: list[str]) -> str | None:
    """The store's name is nearly always the first real line of words at the top."""
    for line in lines[:8]:
        clean = re.sub(r"[^\w&'.\- ]+", " ", line).strip(" .-")
        clean = " ".join(clean.split())
        letters = sum(c.isalpha() for c in clean)
        if letters < 3 or letters < 0.6 * len(clean.replace(" ", "")) or _SKIP_VENDOR.search(clean):
            continue
        if sum(c.isdigit() for c in clean) > 2:
            continue
        return (clean.title() if clean.isupper() else clean)[:60]
    return None


def parse(text: str, today: dt.date) -> dict:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return {"amount": find_amount(lines), "date": find_date(text, today), "vendor": find_vendor(lines)}


def scan(data: bytes, today: dt.date) -> dict:
    return parse(ocr(prepare(data)), today)
