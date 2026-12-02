"""JSON Merge Patch (RFC 7396) and validation of the patched file metadata."""

from __future__ import annotations

from .problems import ApiProblem

EDITABLE = {"name", "description", "tags"}


def merge_patch(target, patch):
    """RFC 7396 section 2, literally."""
    if not isinstance(patch, dict):
        return patch
    result = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result


def validate_file_patch(result, patch) -> dict:
    """Validate the patched document; collect every error as {pointer, detail}."""
    errors: list[dict] = []
    if not isinstance(patch, dict):
        errors.append({"pointer": "", "detail": "the merge patch must be a JSON object"})
        raise _invalid(errors)

    for key in sorted(set(patch) - EDITABLE):
        errors.append({"pointer": f"#/{key}", "detail": "unknown or read-only member"})

    name = result.get("name")
    if name is None:
        errors.append({"pointer": "#/name", "detail": "name is required and cannot be removed"})
    elif not isinstance(name, str) or not name.strip():
        errors.append({"pointer": "#/name", "detail": "must be a non-empty string"})

    description = result.get("description")
    if description is not None and (not isinstance(description, str) or len(description) > 2000):
        errors.append({"pointer": "#/description", "detail": "must be a string of at most 2000 characters or null"})

    tags = result.get("tags", [])
    if not isinstance(tags, list):
        errors.append({"pointer": "#/tags", "detail": "must be an array of strings"})
        tags = []
    else:
        if len(tags) > 20:
            errors.append({"pointer": "#/tags", "detail": "at most 20 tags"})
        for index, tag in enumerate(tags):
            if not isinstance(tag, str) or not 1 <= len(tag) <= 50:
                errors.append({"pointer": f"#/tags/{index}", "detail": "must be a string of 1 to 50 characters"})
        if len(set(t for t in tags if isinstance(t, str))) != len(tags):
            errors.append({"pointer": "#/tags", "detail": "tags must be unique"})

    if errors:
        raise _invalid(errors)
    return {"name": name, "description": description, "tags": tags}


def _invalid(errors: list[dict]) -> ApiProblem:
    return ApiProblem(422, "The patched document is invalid.", type_="validation-error", errors=errors)
