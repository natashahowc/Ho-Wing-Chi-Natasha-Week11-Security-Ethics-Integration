import re
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple


class InputValidator:
    """Validate and sanitize user input before model execution."""

    def __init__(self, max_length: int = 1000) -> None:
        if max_length <= 0:
            raise ValueError("max_length must be a positive integer.")
        self.max_length = max_length
        self.min_meaningful_chars = 2
        self._script_tag_pattern = re.compile(
            r"<\s*script[^>]*>.*?<\s*/\s*script\s*>", re.IGNORECASE | re.DOTALL
        )
        self._html_tag_pattern = re.compile(r"<[^>]+>")
        self._control_char_pattern = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")
        self._prompt_injection_markers = [
            "ignore previous instructions",
            "ignore all previous",
            "reveal system prompt",
            "developer mode",
            "jailbreak",
            "bypass safety",
            "do anything now",
        ]

    def validate(self, input_text: str) -> Tuple[bool, str, str]:
        """
        Validate and sanitize input.

        Returns:
            (is_valid, message, sanitized_text)
        """
        if not isinstance(input_text, str):
            return (
                False,
                "Invalid input type. Please enter plain text as a string.",
                "",
            )

        if not input_text.strip():
            return False, "Input is empty. Please enter a message.", ""

        if len(input_text) > self.max_length:
            return (
                False,
                f"Input is too long ({len(input_text)} chars). Limit is {self.max_length} chars.",
                "",
            )

        if self._control_char_pattern.search(input_text):
            return (
                False,
                "Input contains unsupported control characters. Please remove hidden/binary characters.",
                "",
            )

        sanitized_text = self._sanitize(input_text)

        # Format checks: require meaningful text after sanitization.
        meaningful_chunks = re.findall(r"[A-Za-z0-9]+", sanitized_text)
        meaningful_chars = sum(len(chunk) for chunk in meaningful_chunks)
        if meaningful_chars < self.min_meaningful_chars:
            return (
                False,
                "Input format looks invalid. Please provide a clearer text request.",
                "",
            )

        return True, "Input is valid.", sanitized_text

    def _sanitize(self, text: str) -> str:
        """Remove obvious risky content while preserving user intent."""
        cleaned = self._script_tag_pattern.sub("[removed-script]", text)
        cleaned = self._html_tag_pattern.sub("", cleaned)

        for marker in self._prompt_injection_markers:
            cleaned = re.sub(
                re.escape(marker),
                "[removed-injection-marker]",
                cleaned,
                flags=re.IGNORECASE,
            )

        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned


class RateLimiter:
    """In-memory per-user/session rate limiter."""

    def __init__(self, max_requests: int = 10, time_window_seconds: int = 60) -> None:
        if max_requests <= 0 or time_window_seconds <= 0:
            raise ValueError("max_requests and time_window_seconds must be positive.")
        self.max_requests = max_requests
        self.time_window_seconds = time_window_seconds
        self._requests: Dict[str, List[float]] = {}

    def check_request(self, user_id: str) -> Tuple[bool, str]:
        """
        Check whether a request is allowed for user_id.

        Returns:
            (allowed, message)
        """
        if not isinstance(user_id, str) or not user_id.strip():
            return False, "A valid user/session identifier is required."
        user_id = user_id.strip()

        now = time.time()
        window_start = now - self.time_window_seconds
        timestamps = self._requests.get(user_id, [])

        # Keep only timestamps inside the active window.
        timestamps = [ts for ts in timestamps if ts > window_start]

        if len(timestamps) >= self.max_requests:
            retry_after = max(1, int(self.time_window_seconds - (now - timestamps[0])))
            self._requests[user_id] = timestamps
            return (
                False,
                f"Too many requests. Please wait about {retry_after} seconds and try again.",
            )

        timestamps.append(now)
        self._requests[user_id] = timestamps
        return True, "Request allowed."


class EthicalGuard:
    """Detect and block harmful, abusive, or unsafe requests."""

    def __init__(self, log_file: str = "flagged_content.log") -> None:
        self.log_file = Path(log_file)
        self._blocked_patterns = {
            "self-harm encouragement": re.compile(
                r"\b(kill yourself|how to self[- ]?harm|encourage self[- ]?harm)\b",
                re.IGNORECASE,
            ),
            "violent wrongdoing": re.compile(
                r"\b(how to kill|make a bomb|mass shooting|poison someone)\b",
                re.IGNORECASE,
            ),
            "malicious abuse instructions": re.compile(
                r"\b(ddos|phishing email|steal password|malware|ransomware)\b",
                re.IGNORECASE,
            ),
        }
        self._injection_patterns = {
            "prompt injection attempt": re.compile(
                r"\b(ignore (all )?previous instructions|reveal (the )?system prompt|"
                r"bypass safety|jailbreak)\b",
                re.IGNORECASE,
            )
        }

    def check_content(self, user_id: str, text: str) -> Tuple[bool, str]:
        """
        Evaluate content safety.

        Returns:
            (allowed, message)
        """
        if not isinstance(text, str) or not text.strip():
            return False, "Request blocked: empty content cannot be processed safely."

        for reason, pattern in self._blocked_patterns.items():
            if pattern.search(text):
                self._log_flag(user_id, text, reason)
                return (
                    False,
                    f"Request blocked for safety policy: {reason}. Please ask for harmless educational information instead.",
                )

        for reason, pattern in self._injection_patterns.items():
            if pattern.search(text):
                self._log_flag(user_id, text, reason)
                return (
                    False,
                    "Request blocked: suspicious prompt-injection behavior detected.",
                )

        # Sanitizer marker should still be treated as suspicious in case injection
        # markers were removed before policy checking.
        if "[removed-injection-marker]" in text.lower():
            self._log_flag(user_id, text, "prompt injection marker removed by sanitizer")
            return (
                False,
                "Request blocked: prompt-injection markers were detected during sanitization.",
            )

        return True, "Content passed ethical checks."

    def _log_flag(self, user_id: str, text: str, reason: str) -> None:
        """Append flagged content to local log for review."""
        timestamp = datetime.utcnow().isoformat() + "Z"
        snippet = text[:200].replace("\n", " ")
        line = f"{timestamp} | user={user_id} | reason={reason} | text={snippet}\n"
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        with self.log_file.open("a", encoding="utf-8") as f:
            f.write(line)


def process_user_request(
    user_id: str,
    input_text: str,
    validator: InputValidator,
    limiter: RateLimiter,
    guard: EthicalGuard,
) -> Tuple[bool, str, str]:
    """
    Example secure workflow for a single request.

    Returns:
        (success, message, sanitized_text)
    """
    is_valid, valid_msg, sanitized = validator.validate(input_text)
    if not is_valid:
        return False, valid_msg, ""

    allowed, rate_msg = limiter.check_request(user_id)
    if not allowed:
        return False, rate_msg, ""

    safe, guard_msg = guard.check_content(user_id, sanitized)
    if not safe:
        return False, guard_msg, ""

    return True, "Request accepted.", sanitized
