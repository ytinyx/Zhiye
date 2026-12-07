from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from app.import_process.agent.nodes.node_entry import node_entry
from app.import_process.agent.nodes.node_md_img import node_md_img
from app.import_process.agent.state import create_default_state


IMAGE_NODE = "app.import_process.agent.nodes.node_md_img"


class MarkdownImagesTest(TestCase):
    def make_state(self, directory, content):
        path = Path(directory) / "manual.md"
        path.write_text(content, encoding="utf-8")
        (path.parent / "images").mkdir()
        return node_entry(create_default_state(
            task_id=str(uuid4()),
            local_dir=directory,
            local_file_path=str(path),
        ))

    def test_rewrites_actual_inline_and_reference_images_only(self):
        inline = "![Panel](<images/panel view.png>)"
        with TemporaryDirectory() as directory:
            state = self.make_state(directory, (
                f"# Panel\n\n`{inline}` {inline}\n\n"
                "> Read ![Panel][panel] for details.\n\n"
                "[Original file][panel]\n\n"
                "[panel]: <images/panel view.png>\n\n"
                f"```md\n{inline}\n```\n"
            ))
            asset = Path(directory) / "images" / "panel view.png"
            asset.write_bytes(b"example image bytes")
            store = Mock()
            store.list_objects.return_value = []
            vision_model = Mock()
            vision_model.invoke.return_value = SimpleNamespace(content="Front [panel](schematic)")

            with (
                patch(f"{IMAGE_NODE}.get_llm_client", return_value=vision_model),
                patch(f"{IMAGE_NODE}.get_minio_client", return_value=store),
                patch(f"{IMAGE_NODE}.minio_config", SimpleNamespace(
                    endpoint="127.0.0.1:9000", bucket_name="test-pictures",
                    minio_img_dir="images", minio_secure=False,
                )),
            ):
                state = node_md_img(state)

            markdown = state["md_content"]
            prefix = f"images-markdown/manual/{state['task_id']}/"
            link = ("![Front &#91;panel&#93;(schematic)]"
                    f"(http://127.0.0.1:9000/test-pictures/{prefix}panel%20view.png)")
            self.assertIn(f"`{inline}` {link}", markdown)
            self.assertIn(f"> Read {link} for details.", markdown)
            self.assertIn("[Original file][panel]\n\n[panel]: <images/panel view.png>", markdown)
            self.assertIn(f"```md\n{inline}\n```", markdown)
            self.assertEqual(Path(state["md_path"]).read_text(encoding="utf-8"), markdown)
            self.assertEqual(store.fput_object.call_count, 1)
            store.list_objects.assert_not_called()
            store.remove_objects.assert_not_called()
            self.assertEqual(store.fput_object.call_args.kwargs["object_name"], prefix + "panel view.png")
            messages = vision_model.invoke.call_args.args[0]
            self.assertTrue(messages[0].content[0]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_failed_same_name_import_preserves_images_from_first_task(self):
        with TemporaryDirectory() as first_dir, TemporaryDirectory() as second_dir:
            states = [self.make_state(directory, "![Panel](panel.png)") for directory in (first_dir, second_dir)]
            for directory in (first_dir, second_dir):
                (Path(directory) / "images" / "panel.png").write_bytes(b"example image bytes")
            store = Mock()
            store.list_objects.return_value = []
            store.fput_object.side_effect = [None, OSError("image upload failed")]
            vision_model = Mock()
            vision_model.invoke.return_value = SimpleNamespace(content="Front panel")

            with (
                patch(f"{IMAGE_NODE}.get_llm_client", return_value=vision_model),
                patch(f"{IMAGE_NODE}.get_minio_client", return_value=store),
                patch(f"{IMAGE_NODE}.minio_config", SimpleNamespace(
                    endpoint="127.0.0.1:9000", bucket_name="test-pictures",
                    minio_img_dir="images", minio_secure=False,
                )),
            ):
                first = node_md_img(states[0])
                with self.assertRaisesRegex(OSError, "image upload failed"):
                    node_md_img(states[1])

            first_object, second_object = [call.kwargs["object_name"] for call in store.fput_object.call_args_list]
            self.assertNotEqual(first_object, second_object)
            self.assertIn(first_object, first["md_content"])
            store.list_objects.assert_not_called()
            store.remove_objects.assert_not_called()

    def test_reports_missing_asset_before_accessing_storage_or_vision(self):
        with TemporaryDirectory() as directory:
            state = self.make_state(directory, "![Missing](images/missing.png)")
            with (
                patch(f"{IMAGE_NODE}.get_llm_client", side_effect=AssertionError("unexpected vision call")),
                patch(f"{IMAGE_NODE}.get_minio_client", side_effect=AssertionError("unexpected storage call")),
                self.assertRaisesRegex(ValueError, "images/missing.png"),
            ):
                node_md_img(state)
