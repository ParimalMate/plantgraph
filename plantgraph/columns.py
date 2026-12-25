"""Match the header of a source file to the columns we expect."""

import logging

log = logging.getLogger("plantgraph")


class MissingColumnError(Exception):
    """A source file lacks a column the pipeline cannot work without."""


def map_columns(file_name: str, header: list[str], spec: dict) -> list[str]:
    """Return our name for each column in the header, in file order.

    Renamed columns are translated using the names listed in config.toml.
    Unknown columns are logged and keep their own name.
    """
    if len(set(header)) != len(header):
        raise MissingColumnError(f"{file_name}: the same column name appears twice in {header}")

    ours = {}
    for name, accepted in spec["columns"].items():
        found = [column for column in accepted if column in header]
        if found:
            ours[found[0]] = name
        elif name in spec["required"]:
            raise MissingColumnError(
                f"{file_name}: required column '{name}' is missing. "
                f"Accepted names: {', '.join(accepted)}. The file has: {', '.join(header)}"
            )
        else:
            log.warning("%s: optional column '%s' is missing", file_name, name)

    for column in header:
        if column not in ours:
            log.warning("%s: new column '%s' (kept, not used)", file_name, column)
    return [ours.get(column, column) for column in header]
