"""Where intake photos live before and after the draft becomes a case."""
import shutil
from pathlib import Path

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
from app.reports.models import IntakePhoto
from app.storage.files import (
    UnsafePath,
    confined_path,
    incident_dir,
    pdf_image_path_for,
    preview_path_for,
    thumbnail_path_for,
    to_preview_url,
    to_public_url,
    to_thumbnail_url,
)


def intake_dir(report_id: str) -> Path:
    """storage/intake/{report_id}/ -- one folder per draft, so deleting or
    finalizing a draft is a single rmtree. Deliberately not incident_dir(),
    which is keyed on the current month and would split a draft whose
    uploads straddle a month boundary across two folders."""
    d = confined_path(Path(settings.storage_dir) / "intake", report_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def remove_intake_dir(report_id: str) -> None:
    try:
        d = confined_path(Path(settings.storage_dir) / "intake", report_id)
    except UnsafePath:
        # Never the intake folder itself ("") or anything outside it.
        return
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)


def ordered_photos(db: Session, report_id: str) -> list[IntakePhoto]:
    """Case photo order: the browser's position (files sorted by name, which
    is camera order), upload time as the tie-break. P01, P02... and the final
    photo_00, photo_01... filenames both follow this order."""
    return (
        db.query(IntakePhoto)
        .filter(IntakePhoto.report_id == report_id)
        .order_by(IntakePhoto.position, IntakePhoto.created_at)
        .all()
    )


def first_photo_paths(db: Session, report_ids) -> dict[str, str]:
    """{draft id: path of its first photo in ordered_photos' order}, in one
    query for the whole case list (GET /reports' thumbnails), where it used
    to be one query per draft. Drafts with no photo are left out."""
    ids = [i for i in report_ids if i]
    if not ids:
        return {}
    rank = (
        func.row_number()
        .over(partition_by=IntakePhoto.report_id, order_by=(IntakePhoto.position, IntakePhoto.created_at))
        .label("rank")
    )
    ranked = db.query(IntakePhoto.report_id, IntakePhoto.path, rank).filter(IntakePhoto.report_id.in_(ids)).subquery()
    rows = db.query(ranked.c.report_id, ranked.c.path).filter(ranked.c.rank == 1).all()
    return {report_id: path for report_id, path in rows}


def photo_label(index: int) -> str:
    return f"P{index + 1:02d}"


def ai_input_path(photo_path: str) -> str:
    """The 1600px WebP preview made at upload when there is one -- typically
    ~200KB against a 2-8MB original, and still sharp enough to read a log
    card. Falls back to the original (e.g. HEIC, which Pillow can't open)."""
    preview = preview_path_for(photo_path)
    return str(preview) if preview.exists() else photo_path


def is_readable_image(path) -> bool:
    """Whether Pillow can open this file as an image and its data checks
    out (Image.verify). Extension checks alone let anything through under a
    .jpg name. Used for dashboard uploads (api/intake.py) and public
    Telegram reports (intake/public.py)."""
    try:
        from PIL import Image

        from app.storage.files import PHOTO_FORMATS, _open_slot, structure_ok
    except Exception:
        return False
    # Bounded first (review D2-fourth H1: what Pillow walks at open), then
    # only as a photo format (D2-third H2), only so many at once. No slot in
    # time: PhotoNotStored (busy, 503) -- not "not a photo".
    if not structure_ok(path):
        return False
    with _open_slot():
        try:
            with Image.open(path, formats=PHOTO_FORMATS) as im:
                im.verify()
            return True
        except Exception:
            return False


def serialize_photo(photo: IntakePhoto, label: str) -> dict:
    return {
        "id": photo.id,
        "label": label,
        "position": photo.position,
        "name": photo.original_name,
        "size_bytes": photo.size_bytes,
        "url": to_public_url(photo.path),
        "thumb_url": to_thumbnail_url(photo.path),
        "preview_url": to_preview_url(photo.path),
        "kind": photo.kind,
        "area": photo.area,
        "quality": photo.quality,
        "shows_damage": photo.shows_damage,
        "part": photo.part,
        "note": photo.note,
        "kind_source": photo.kind_source,
        "excluded": photo.excluded,
    }


def copy_into_case(report_id: str, photos: list[IntakePhoto]) -> list[str]:
    """Copies the draft's photos to the report's permanent photos/ folder as
    photo_00, photo_01... (the same naming save_photo uses), with their
    thumbnail/preview/PDF image instead of regenerating them. Returns the new
    paths, in order, for Report.photo_paths -- one per photo passed, so the
    caller must pass only photos whose file exists, or the P-numbers it
    assigned would point at the wrong photos.

    Copies rather than moves: the originals stay in the draft folder until
    finalize has committed, so a failure in between leaves a draft that can
    simply be finalized again (and a retry overwrites these same copies)."""
    dest_dir = incident_dir(report_id) / "photos"
    paths: list[str] = []
    for index, photo in enumerate(photos):
        src = Path(photo.path)
        dest = dest_dir / f"photo_{index:02d}{src.suffix or '.jpg'}"
        shutil.copy2(src, dest)
        for derived in (thumbnail_path_for, preview_path_for, pdf_image_path_for):
            existing = derived(str(src))
            if existing.exists():
                shutil.copy2(existing, derived(str(dest)))
        paths.append(str(dest))
    return paths
