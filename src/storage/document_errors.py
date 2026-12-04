"""Shared document-storage conflict and OneLake error classification."""


class DocumentConflictError(RuntimeError):
    """Raised when a concurrent writer advanced the revision mid-update."""


def is_missing_onelake_path(error: object) -> bool:
    """Return whether a OneLake response confirms that a path is absent."""
    code = getattr(error, "error_code", None)
    return (
        getattr(error, "status_code", None) == 404
        and isinstance(code, str)
        and code.casefold() in {"blobnotfound", "pathnotfound"}
    )
