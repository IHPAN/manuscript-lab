from ..extensions import db
from ..models import HTRComparison, ScanText
from .htr_metrics import compute_htr_metrics, make_html_diff


def fill_missing_htr_comparisons(normalization_profile: str) -> tuple[int, int]:
    primary_truths = (
        ScanText.query.filter_by(text_type="ground_truth", main_ground_truth=True)
        .order_by(ScanText.scan_id.asc(), ScanText.id.asc())
        .all()
    )
    primary_by_scan = {}
    for text in primary_truths:
        primary_by_scan.setdefault(text.scan_id, text)

    if not primary_by_scan:
        return 0, 0

    scan_ids = list(primary_by_scan)
    candidates = (
        ScanText.query.filter(
            ScanText.scan_id.in_(scan_ids),
            ScanText.text_type == "htr_model_output",
        )
        .order_by(ScanText.scan_id.asc(), ScanText.id.asc())
        .all()
    )
    existing_pairs = set(
        db.session.query(
            HTRComparison.scan_id,
            HTRComparison.reference_text_id,
            HTRComparison.candidate_text_id,
        )
        .filter(HTRComparison.scan_id.in_(scan_ids))
        .all()
    )

    created = 0
    updated_scan_ids = set()
    for candidate in candidates:
        reference = primary_by_scan[candidate.scan_id]
        pair = (candidate.scan_id, reference.id, candidate.id)
        if pair in existing_pairs:
            continue

        metrics = compute_htr_metrics(reference.content, candidate.content, profile=normalization_profile)
        db.session.add(
            HTRComparison(
                scan_id=candidate.scan_id,
                reference_text_id=reference.id,
                candidate_text_id=candidate.id,
                cer=metrics["cer"],
                wer=metrics["wer"],
                normalization_profile=normalization_profile,
                diff_html=make_html_diff(metrics["reference_normalized"], metrics["candidate_normalized"]),
            )
        )
        existing_pairs.add(pair)
        created += 1
        updated_scan_ids.add(candidate.scan_id)

    return created, len(updated_scan_ids)
