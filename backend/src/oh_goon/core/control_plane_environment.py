"""Host settings reserved for Oh-Goon control processes."""

from oh_goon.core import local_access_protocol
from oh_goon.core.sqlite_journal_vocabulary import SQLITE_JOURNAL_MODE_ENV
from oh_goon.core.strict_executor_authority import STRICT_EXECUTOR_AUTHORITY_ENVIRONMENT


def control_plane_environment_names() -> tuple[str, ...]:
    return (
        "OH_GOON_DB",
        "OH_GOON_LEAGUE_FILE",
        local_access_protocol.LOCAL_ACCESS_ENV,
        "OH_GOON_PROGRESS_FD",
        SQLITE_JOURNAL_MODE_ENV,
        *STRICT_EXECUTOR_AUTHORITY_ENVIRONMENT,
    )


def is_control_plane_environment_name(name: str) -> bool:
    return name.upper() in control_plane_environment_names()
