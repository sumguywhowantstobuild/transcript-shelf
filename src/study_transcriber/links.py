"""The address a note stores for a video: only what addresses the video, never the share tracking codes.

Phone apps add codes to the links they share (Instagram's ``rpxt``, X's ``a`` and ``s``, TikTok's
``is_from_webapp``, YouTube's ``si``). The line keeps the pasted link as it was, because that is what is
downloaded; the note keeps this cleaned address. The parameters kept are an allow list per platform; an
unknown site may address its video by a parameter, so for it only the fragment is dropped.
"""

# Exact, case-sensitive parameter names that address the video. ``x`` is here before the platform mapping
# gives X its own name (a later task), so a link filed as ``other`` today keeps all its parameters.
_KEPT_PARAMETERS = {
    "youtube": ("v",),
    "facebook": ("v", "story_fbid", "id"),
    "tiktok": (),
    "instagram": (),
    "x": (),
}


def clean_page_url(url: str, platform: str) -> str:
    """The address without its fragment and, for a platform in the table, with only the parameters that
    address the video, in their original order and encoding. The scheme, host and path are kept exactly as
    given. Text that is not a link (no ``://``) comes back unchanged. The text is cut apart, never parsed,
    so no input can make it fail."""
    if "://" not in url:
        return url
    without_fragment = url.partition("#")[0]
    kept = _KEPT_PARAMETERS.get(platform)
    if kept is None:
        return without_fragment
    base, mark, query = without_fragment.partition("?")
    pieces = [piece for piece in query.split("&") if piece.partition("=")[0] in kept] if mark else []
    return base + "?" + "&".join(pieces) if pieces else base
