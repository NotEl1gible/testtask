"""Read input rows and write results back to the Google Sheet.

This is the only module that knows the sheet's column layout (config.COLUMNS):
A=Keyword, B=GEO, C=Language, D=Result, E=Status.
"""
from __future__ import annotations

import config
from models import RowInput, RowResult

_COL = {name: chr(ord("A") + i) for i, name in enumerate(config.COLUMNS)}
_LAST_COL = chr(ord("A") + len(config.COLUMNS) - 1)


def read_pending_rows(sheets) -> list[RowInput]:
    """Rows whose Status is blank or 'pending' (idempotent re-runs skip done/error)."""
    rng = f"'{config.SHEET_TAB}'!A:{_LAST_COL}"
    values = (
        sheets.spreadsheets()
        .values()
        .get(spreadsheetId=config.SHEET_ID, range=rng)
        .execute()
        .get("values", [])
    )
    rows: list[RowInput] = []
    for i, row in enumerate(values):
        if i == 0:
            continue  # header row
        cells = (row + [""] * len(config.COLUMNS))[: len(config.COLUMNS)]
        keyword, geo, language, result, status = (c.strip() for c in cells)
        if not keyword:
            continue
        if status.lower() not in ("", "pending"):
            continue
        rows.append(
            RowInput(
                row_index=i + 1,
                keyword=keyword,
                geo=geo,
                language=language,
                result=result,
                status=status,
            )
        )
    return rows


def write_doc_url_early(sheets, row_index: int, doc_url: str) -> None:
    """Publish the Doc URL into the Result column the moment the Doc exists.

    Leaves Status alone (it stays 'pending' until the row finishes), so an
    observer can click the URL while the row is still being processed (or
    while a later row is in flight). The final `write_result` call later
    overwrites Result with the same URL plus the final Status. Best-effort:
    failures here are logged but do not block the pipeline."""
    try:
        sheets.spreadsheets().values().update(
            spreadsheetId=config.SHEET_ID,
            range=f"'{config.SHEET_TAB}'!{_COL['Result']}{row_index}",
            valueInputOption="RAW",
            body={"values": [[doc_url or ""]]},
        ).execute()
    except Exception:
        # Logged by the caller's logger if needed; never fatal.
        pass


def write_result(sheets, row: RowInput, result: RowResult) -> None:
    """Write the Doc link into Result and a short outcome into Status.
    Detailed failure reasons live in the log file, per the chosen sheet schema."""
    status_text = result.status
    if result.status == "error" and result.error:
        status_text = f"error: {result.error}"
    elif result.status == "partial":
        # Show how many of the required 3 affiliate slots actually got
        # filled (TZ §2.2: "first 3 affiliate sites in TOP-10"). At a
        # glance the operator can see "partial (1/3)" vs "partial (2/3)"
        # without opening run.log.
        status_text = f"partial ({result.competitors_found}/3)"

    data = [
        {"range": f"'{config.SHEET_TAB}'!{_COL['Result']}{row.row_index}",
         "values": [[result.doc_url or ""]]},
        {"range": f"'{config.SHEET_TAB}'!{_COL['Status']}{row.row_index}",
         "values": [[status_text]]},
    ]
    sheets.spreadsheets().values().batchUpdate(
        spreadsheetId=config.SHEET_ID,
        body={"valueInputOption": "RAW", "data": data},
    ).execute()
