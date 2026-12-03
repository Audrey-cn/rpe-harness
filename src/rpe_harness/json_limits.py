"""Stable JSON container limits independent of interpreter recursion behavior."""

MAX_JSON_DEPTH = 64


def check_json_nesting(text: str, max_depth: int = MAX_JSON_DEPTH) -> None:
    """Reject excessive containers before decoding; leave grammar to the decoder.

    Structural characters inside a JSON string, including escaped quotes and
    backslashes, do not contribute to its nesting depth.
    """
    depth = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '{[':
            depth += 1
            if depth > max_depth:
                raise RecursionError(f'JSON nesting exceeds {max_depth} containers')
        elif char in '}]':
            depth -= 1
