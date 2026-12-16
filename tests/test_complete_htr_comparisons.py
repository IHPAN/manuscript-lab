import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from app import create_app
from app.config import Config
from app.extensions import db
from app.models import HTRComparison, Scan, ScanText, User


class CompleteHTRComparisonsTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        temporary_path = Path(self.temporary_directory.name)
        test_config = type(
            "TestConfig",
            (Config,),
            {
                "TESTING": True,
                "WTF_CSRF_ENABLED": False,
                "SECRET_KEY": "test-secret",
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{temporary_path / 'test.db'}",
                "UPLOAD_FOLDER": str(temporary_path / "uploads"),
                "THUMBNAIL_FOLDER": str(temporary_path / "uploads" / "thumbs"),
            },
        )
        self.app = create_app(test_config)
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.addCleanup(db.engine.dispose)
        self.addCleanup(db.session.remove)
        db.create_all()

        user = User(username="historian")
        user.set_password("test-password")
        db.session.add(user)

        first_scan = Scan(title="Skan z brakującym porównaniem")
        other_scan = Scan(title="Drugi skan z brakującym porównaniem")
        without_primary = Scan(title="Bez podstawowego ground truth")
        diplomatic_primary = Scan(title="Inny typ ground truth")
        already_compared = Scan(title="Już porównany")
        db.session.add_all([first_scan, other_scan, without_primary, diplomatic_primary, already_compared])
        db.session.flush()

        self.first_reference = ScanText(
            scan=first_scan, text_type="ground_truth", main_ground_truth=True, content="Ala ma kota"
        )
        self.first_candidate = ScanText(scan=first_scan, text_type="htr_model_output", content="Ala ma koty")
        self.existing_candidate = ScanText(scan=first_scan, text_type="htr_model_output", content="Ala ma kota")
        self.other_reference = ScanText(
            scan=other_scan, text_type="ground_truth", main_ground_truth=True, content="Drugi tekst"
        )
        self.other_candidate = ScanText(scan=other_scan, text_type="htr_model_output", content="Drugi tekst")
        db.session.add_all(
            [
                self.first_reference,
                self.first_candidate,
                self.existing_candidate,
                self.other_reference,
                self.other_candidate,
                ScanText(scan=without_primary, text_type="ground_truth", content="Wzorzec"),
                ScanText(scan=without_primary, text_type="htr_model_output", content="Wynik"),
                ScanText(
                    scan=diplomatic_primary,
                    text_type="ground_truth_diplomatic",
                    main_ground_truth=True,
                    content="Wzorzec",
                ),
                ScanText(scan=diplomatic_primary, text_type="htr_model_output", content="Wynik"),
                ScanText(scan=already_compared, text_type="ground_truth", main_ground_truth=True, content="Raz"),
                ScanText(scan=already_compared, text_type="htr_model_output", content="Raz"),
            ]
        )
        db.session.flush()
        existing_reference, existing_output = already_compared.texts.order_by(ScanText.id.asc()).all()
        db.session.add_all(
            [
                HTRComparison(
                    scan_id=first_scan.id,
                    reference_text_id=self.first_reference.id,
                    candidate_text_id=self.existing_candidate.id,
                    normalization_profile="raw",
                ),
                HTRComparison(
                    scan_id=already_compared.id,
                    reference_text_id=existing_reference.id,
                    candidate_text_id=existing_output.id,
                    normalization_profile="lowercase",
                ),
            ]
        )
        db.session.commit()

        self.client = self.app.test_client()
        login = self.client.post(
            "/auth/login",
            data={"username": "historian", "password": "test-password"},
        )
        self.assertEqual(login.status_code, 302)

    def test_completes_only_missing_primary_ground_truth_pairs(self):
        page = self.client.get("/scans/")
        page_html = page.get_data(as_text=True)
        self.assertIn('id="htr-comparisons-dialog"', page_html)
        self.assertIn("Uzupełnij porównania HTR", page_html)
        self.assertRegex(
            page_html,
            r'<option[^>]*selected[^>]*value="lowercase"|<option[^>]*value="lowercase"[^>]*selected',
        )

        response = self.client.post(
            "/scans/complete-htr-comparisons",
            data={"normalization_profile": "lowercase"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Nowe porównania: 2; skany: 2", response.get_data(as_text=True))

        comparisons = HTRComparison.query.order_by(HTRComparison.id.asc()).all()
        self.assertEqual(len(comparisons), 4)
        new_pairs = {(item.reference_text_id, item.candidate_text_id) for item in comparisons[2:]}
        self.assertEqual(
            new_pairs,
            {
                (self.first_reference.id, self.first_candidate.id),
                (self.other_reference.id, self.other_candidate.id),
            },
        )
        for comparison in comparisons[2:]:
            self.assertEqual(comparison.normalization_profile, "lowercase")
            self.assertIsNotNone(comparison.cer)
            self.assertIsNotNone(comparison.wer)
            self.assertTrue(comparison.diff_html)

        second_run = self.client.post(
            "/scans/complete-htr-comparisons",
            data={"normalization_profile": "lowercase_no_punct"},
            follow_redirects=True,
        )
        self.assertIn("Brak nowych par", second_run.get_data(as_text=True))
        self.assertEqual(HTRComparison.query.count(), 4)

        later_output = ScanText(
            scan_id=self.first_reference.scan_id,
            text_type="htr_model_output",
            content="ALA MA KOTA",
        )
        db.session.add(later_output)
        db.session.commit()
        third_run = self.client.post(
            "/scans/complete-htr-comparisons",
            data={"normalization_profile": "raw"},
            follow_redirects=True,
        )
        self.assertIn("Nowe porównania: 1; skany: 1", third_run.get_data(as_text=True))
        self.assertEqual(HTRComparison.query.count(), 5)
        later_comparison = HTRComparison.query.order_by(HTRComparison.id.desc()).first()
        self.assertEqual(later_comparison.normalization_profile, "raw")
        self.assertGreater(later_comparison.cer, 0)

    def test_rejects_unknown_normalization_profile(self):
        response = self.client.post(
            "/scans/complete-htr-comparisons",
            data={"normalization_profile": "unknown"},
            follow_redirects=True,
        )
        self.assertIn("Nie udało się potwierdzić operacji", response.get_data(as_text=True))
        self.assertEqual(HTRComparison.query.count(), 2)

    def test_post_requires_valid_form(self):
        self.app.config["WTF_CSRF_ENABLED"] = True
        response = self.client.post(
            "/scans/complete-htr-comparisons",
            data={"normalization_profile": "lowercase"},
            follow_redirects=True,
        )
        self.assertIn("Nie udało się potwierdzić operacji", response.get_data(as_text=True))
        self.assertEqual(HTRComparison.query.count(), 2)


if __name__ == "__main__":
    unittest.main()
