"""The size guard caps individual files and aggregate data files."""

from __future__ import annotations

from check_tree_size import MAX_DATA_BYTES, MAX_FILE_BYTES, problems


def test_small_tree_passes_and_code_is_not_data() -> None:
    assert problems({"a.py": 10, "uv.lock": 100_000}) == []


def test_data_total_at_limit_passes_and_over_limit_reports_largest_files() -> None:
    at_limit = {f"data/{index}.bin": 250_000 for index in range(6)}
    assert problems(at_limit) == []
    over_limit = {**at_limit, "data/extra.bin": 1}
    messages = problems(over_limit)
    message = next(text for text in messages if "tracked data files total" in text)
    assert "1500001 bytes" in message
    assert "limit is 1500000" in message
    assert "data/0.bin (250000 bytes)" in message


def test_unknown_type_counts_as_data() -> None:
    messages = problems({"mystery.unknown": MAX_DATA_BYTES + 1})
    message = next(text for text in messages if "tracked data files total" in text)
    assert "mystery.unknown" in message


def test_single_file_limit_is_enforced_for_any_type() -> None:
    (message,) = problems({"large.py": MAX_FILE_BYTES + 1})
    assert "large.py" in message
    assert "250000 byte file limit" in message
