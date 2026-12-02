"""Extension link relations (CURIE prefix `pd`), each documented at /rels/{rel}.

IANA-registered relations (self, up, item, collection, edit, edit-media, enclosure, related,
first, prev, next, last, service-desc, service-doc, describedby) are used wherever they fit.
"""

EXTENSION_RELS: dict[str, str] = {
    "root-folder": "The root folder of the storage. GET lists the top-level folders and files.",
    "folder": "Templated link to a folder by its path, e.g. /folders/guest/photos.",
    "file": "Templated link to the metadata of a file by its path, e.g. /files/guest/a.pdf.",
    "shares": "The collection of share links of the authenticated user (owner only).",
    "trash": "The trash: deleted files and folders that can be restored (owner only).",
    "me": "The currently authenticated user, its role and permissions.",
    "upload": "POST target inside a folder: multipart/form-data with a part named 'file' uploads "
    "a new file, application/json {\"name\": ...} creates a subfolder.",
    "create-share": "POST target to create a public share link for this file: "
    "application/json {\"file\": \"/files/...\", \"expiresInHours\": 24}.",
    "restore": "POST target (no body) that restores a trashed entry to its original path.",
}
