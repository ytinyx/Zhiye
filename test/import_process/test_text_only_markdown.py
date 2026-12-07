from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from app.import_process.agent.nodes.node_document_split import node_document_split
from app.import_process.agent.nodes.node_entry import node_entry
from app.import_process.agent.nodes.node_md_img import node_md_img
from app.import_process.agent.state import create_default_state


class TextOnlyMarkdownTest(TestCase):
    def make_state(self, path, content):
        path.write_text(content, encoding="utf-8")
        return node_entry(create_default_state(
            task_id=str(uuid4()),
            local_dir=str(path.parent),
            local_file_path=str(path),
        ))

    def test_markdown_without_images_reaches_document_split(self):
        for content in (
            "# Example\n\nThe setting is 42.",
            "# Markdown syntax\n\n`![example](images/sample.png)`\n\n"
            "```md\n![example](images/sample.png)\n```",
        ):
            with self.subTest(content=content), TemporaryDirectory() as directory:
                path = Path(directory) / "manual.md"
                state = self.make_state(path, content)
                with patch(
                    "app.import_process.agent.nodes.node_md_img.get_minio_client",
                    side_effect=AssertionError("Text-only Markdown must not access MinIO"),
                ):
                    state = node_document_split(node_md_img(state))

                self.assertEqual(state["md_path"], str(path))
                self.assertEqual(state["chunks"][0]["content"], content)

    def test_markdown_with_images_still_requires_image_directory(self):
        for content in (
            "![Panel](images/panel.png)",
            "![Panel][panel]\n\n[panel]: images/panel.png",
        ):
            with self.subTest(content=content), TemporaryDirectory() as directory:
                state = self.make_state(Path(directory) / "manual.md", content)
                with self.assertRaisesRegex(ValueError, "images"):
                    node_md_img(state)

    def test_text_only_pdf_result_does_not_require_image_storage(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "manual.PDF"
            state = self.make_state(path, "%PDF-sample")
            markdown = path.with_suffix(".md")
            content = "# Example\n\nThis PDF contains text only."
            markdown.write_text(content, encoding="utf-8")
            state["md_path"] = str(markdown)

            with patch(
                "app.import_process.agent.nodes.node_md_img.get_minio_client",
                side_effect=AssertionError("Text-only PDF must not access MinIO"),
            ):
                state = node_document_split(node_md_img(state))

            self.assertEqual(state["md_path"], str(markdown))
            self.assertEqual(state["chunks"][0]["content"], content)
