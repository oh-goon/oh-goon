"""Run the existing supervised repository-evidence tool through its public API."""

import sys

from oh_goon.integrations.hashmarks import (
    HashmarksRuntimeContractError,
    agent_evidence_main,
    loaded_hashmarks_version,
    require_hashmarks_environment,
)


def main() -> int:
    if sys.argv[1:] == ["--check-environment"]:
        try:
            require_hashmarks_environment()
        except HashmarksRuntimeContractError as error:
            print(error, file=sys.stderr)
            return 1
        print(f"Hashmarks {loaded_hashmarks_version()} matches the selected environment")
        return 0
    return agent_evidence_main()


if __name__ == "__main__":
    raise SystemExit(main())
