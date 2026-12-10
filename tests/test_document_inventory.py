"""Pruebas básicas de inventario e integridad para ``src.document_inventory``."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.document_inventory import (
    DEFAULT_PAPERS_REL_DIR,
    DEFAULT_PROJECT_ROOT,
    build_document_inventory,
    run_inventory,
)

from src.document_inventory import DEFAULT_PAPERS_REL_DIR as _PAPERS_DIR_FOR_CORPUS  # noqa: E402
from src.document_inventory import DEFAULT_PROJECT_ROOT as _PROJECT_ROOT_FOR_CORPUS  # noqa: E402

EXPECTED_PAPER_IDS = [
    "01_Meigs_2008_Type_2_Diabetes",
    "02_Cohen_2018_CancerSEEK",
    "03_Strittmatter_1993_APOE_Alzheimers",
    "04_Parsons_2008_Glioblastoma",
    "05_Mathys_2019_Alzheimers_Single_Cell",
]


def _snapshot_directory(target_dir: Path) -> dict[str, tuple[int, int, str]]:
    """Calcula (tamaño, mtime_ns, sha256) para todos los archivos bajo ``target_dir``."""
    snapshot: dict[str, tuple[int, int, str]] = {}
    for path in sorted(target_dir.rglob("*")):
        if path.is_file():
            rel = path.relative_to(target_dir).as_posix()
            stat = path.stat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snapshot[rel] = (stat.st_size, stat.st_mtime_ns, digest)
    return snapshot


@unittest.skipUnless(
    (_PROJECT_ROOT_FOR_CORPUS / _PAPERS_DIR_FOR_CORPUS).is_dir(),
    "CORPUS: requires the hackathon starter papers in Data/AI_Robotix_Hackathon_Papers "
    "(not distributed with the repository)",
)
class TestDocumentInventoryRealDataset(unittest.TestCase):
    """Verifica detección de los 5 artículos reales e inmutabilidad de los datos."""

    def setUp(self) -> None:
        self.papers_dir = DEFAULT_PROJECT_ROOT / DEFAULT_PAPERS_REL_DIR

    def test_five_papers_detected_and_no_original_files_modified(self) -> None:
        before_snapshot = _snapshot_directory(self.papers_dir)

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_file = Path(tmp_dir) / "document_inventory.json"
            inventory, saved_path = run_inventory(output_path=out_file)

            self.assertTrue(saved_path.is_file())
            loaded = json.loads(saved_path.read_text(encoding="utf-8"))

        after_snapshot = _snapshot_directory(self.papers_dir)

        # Ningún archivo original fue creado, eliminado ni modificado.
        self.assertEqual(before_snapshot, after_snapshot)

        # Los cinco artículos fueron detectados en orden.
        self.assertEqual(inventory["summary"]["total_papers"], 5)
        detected_ids = [paper["paper_id"] for paper in inventory["papers"]]
        self.assertEqual(detected_ids, EXPECTED_PAPER_IDS)
        self.assertEqual(loaded["summary"]["total_papers"], 5)

        # Sin errores de lectura ni archivos vacíos en el dataset real.
        self.assertEqual(inventory["summary"]["error_count"], 0)
        self.assertEqual(inventory["summary"]["empty_files"], [])

        # Todos los formatos requeridos están presentes y clasificados.
        by_format = inventory["summary"]["by_format"]
        for expected_fmt in (
            "PDF",
            "CSV",
            "XLSX",
            "XLS",
            "RDA",
            "RD",
            "MD",
            "DESCRIPTION",
        ):
            self.assertGreater(
                by_format.get(expected_fmt, 0),
                0,
                f"Se esperaba al menos un archivo de formato {expected_fmt}",
            )

        # Roles documentales distinguidos correctamente.
        by_role = inventory["summary"]["by_role"]
        self.assertEqual(by_role.get("main_document"), 5)
        self.assertEqual(by_role.get("correction"), 2)
        self.assertEqual(by_role.get("supplement"), 2)
        self.assertGreater(by_role.get("data", 0), 0)
        self.assertGreater(by_role.get("documentation", 0), 0)

        # LICENSE (sin extensión y fuera de los 8 formatos explícitos) se conserva sin descartarse.
        self.assertIn(
            "Data/AI_Robotix_Hackathon_Papers/04_Parsons_2008_Glioblastoma/"
            "data/bioconductor_documentation/LICENSE",
            inventory["summary"]["unrecognized_extension_files"],
        )

    def test_original_files_match_sources_manifest_checksums(self) -> None:
        manifest_path = self.papers_dir / "sources.csv"
        self.assertTrue(manifest_path.is_file())

        with manifest_path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            rows = list(reader)

        self.assertGreater(len(rows), 0)
        for row in rows:
            target = self.papers_dir / row["file"]
            self.assertTrue(target.is_file(), f"Falta archivo original: {row['file']}")
            actual_sha256 = hashlib.sha256(target.read_bytes()).hexdigest()
            self.assertEqual(
                actual_sha256,
                row["sha256"],
                f"Checksum alterado en {row['file']}",
            )


class TestDocumentInventoryEdgeCases(unittest.TestCase):
    """Verifica manejo de archivos vacíos, extensiones desconocidas y errores."""

    def test_empty_and_unknown_files_are_kept_and_flagged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_root_str:
            tmp_root = Path(tmp_root_str)
            papers_root = tmp_root / "Data" / "AI_Robotix_Hackathon_Papers"
            paper_a = papers_root / "01_Synthetic_Paper"
            (paper_a / "data").mkdir(parents=True)

            (paper_a / "paper.pdf").write_bytes(b"%PDF-1.4 sample")
            (paper_a / "data" / "empty.csv").write_bytes(b"")
            (paper_a / "mystery.unknownext").write_bytes(b"custom payload")

            inventory = build_document_inventory(
                papers_dir=papers_root,
                project_root=tmp_root,
            )

            self.assertEqual(inventory["summary"]["total_papers"], 1)
            self.assertEqual(inventory["summary"]["total_files"], 3)
            self.assertEqual(
                inventory["summary"]["empty_files"],
                [
                    "Data/AI_Robotix_Hackathon_Papers/01_Synthetic_Paper/data/empty.csv"
                ],
            )
            self.assertEqual(
                inventory["summary"]["unrecognized_extension_files"],
                [
                    "Data/AI_Robotix_Hackathon_Papers/01_Synthetic_Paper/mystery.unknownext"
                ],
            )
            self.assertEqual(
                inventory["summary"]["unknown_files"],
                [
                    "Data/AI_Robotix_Hackathon_Papers/01_Synthetic_Paper/mystery.unknownext"
                ],
            )

    def test_missing_papers_directory_does_not_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_root_str:
            tmp_root = Path(tmp_root_str)
            missing_dir = tmp_root / "non_existent_folder"

            inventory = build_document_inventory(
                papers_dir=missing_dir,
                project_root=tmp_root,
            )

            self.assertEqual(inventory["summary"]["total_papers"], 0)
            self.assertEqual(inventory["summary"]["error_count"], 1)
            self.assertEqual(
                inventory["summary"]["errors"][0]["error_type"],
                "FileNotFoundError",
            )

    def test_unreadable_file_is_recorded_without_stopping_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_root_str:
            tmp_root = Path(tmp_root_str)
            papers_root = tmp_root / "Data" / "AI_Robotix_Hackathon_Papers"
            paper_a = papers_root / "01_Synthetic_Paper"
            paper_a.mkdir(parents=True)

            good_file = paper_a / "README.md"
            locked_file = paper_a / "paper.pdf"
            good_file.write_text("# Readme\n", encoding="utf-8")
            locked_file.write_bytes(b"%PDF-1.4")

            original_open = Path.open

            def _mock_open(path_self: Path, *args, **kwargs):
                if path_self.name == "paper.pdf":
                    raise PermissionError("Permiso denegado simulado")
                return original_open(path_self, *args, **kwargs)

            with patch.object(Path, "open", autospec=True, side_effect=_mock_open):
                inventory = build_document_inventory(
                    papers_dir=papers_root,
                    project_root=tmp_root,
                )

            self.assertEqual(inventory["summary"]["total_files"], 2)
            self.assertEqual(inventory["summary"]["error_count"], 1)
            files_by_name = {
                item["name"]: item for item in inventory["papers"][0]["files"]
            }
            self.assertFalse(files_by_name["paper.pdf"]["is_readable"])
            self.assertIn("PermissionError", files_by_name["paper.pdf"]["read_error"])
            self.assertTrue(files_by_name["README.md"]["is_readable"])


if __name__ == "__main__":
    unittest.main()
