from pathlib import Path

from app import storage
from app.models import BatchReport, BatchStatus


def test_save_report_retries_temporary_replace_denial(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(storage.settings, "app_data_dir", tmp_path)
    report = BatchReport(
        batch_id="windows-lock-retry",
        status=BatchStatus.processing,
        total=1,
    )
    target = storage.report_path(report.batch_id)
    target.parent.mkdir(parents=True, exist_ok=True)

    original_replace = Path.replace
    attempts = 0

    def temporarily_locked_replace(source: Path, destination: Path) -> Path:
        nonlocal attempts
        if destination == target and attempts < 2:
            attempts += 1
            raise PermissionError(5, "temporarily locked")
        return original_replace(source, destination)

    monkeypatch.setattr(Path, "replace", temporarily_locked_replace)

    storage.save_report(report)

    assert attempts == 2
    assert storage.load_report(report.batch_id).status == BatchStatus.processing
