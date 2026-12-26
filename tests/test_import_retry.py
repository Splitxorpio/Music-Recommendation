"""A history-upload import can be retried after a crash: the upload is kept until the run ends, then deleted.
(Found by an intermittent e2e failure: the import deleted the file, then a crash before the run saved its
progress re-ran the import against a missing file.)"""
from conftest import make_user
from fakes import providers
from frequency import db, userdata
from frequency.services import library
from seed import seed_analysis


def test_import_twice_succeeds_and_file_is_deleted_only_by_the_run_end():
    uid = make_user("a@x.com")
    seed_analysis(uid, range(0, 3))                      # songs the upload refers to are already in the catalog: no network
    path = library.save_upload(uid, "Streaming_History_Audio_2026.json", providers.history_upload(range(0, 3)))
    first = library.import_history(uid, path)
    from pathlib import Path
    assert Path(path).exists(), "still there: the run may need to import again"
    second = library.import_history(uid, path)           # what a retry after a crash does
    assert second["songs"] == first["songs"] > 0
    with db.as_user(uid) as cur:
        lib = userdata.library(cur)
    assert any("history_90d" in s for s in lib.values())
    library.delete_upload(path)                          # what the end of the run does
    assert not Path(path).exists()
    library.delete_upload(path)                          # and deleting twice is harmless
