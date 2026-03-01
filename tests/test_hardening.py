import uuid
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as app_module


class HardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app_module.app)

    def test_mutating_get_endpoints_are_disallowed(self) -> None:
        cases = [
            ("/delete", {"collection": "default", "doc_id": "x"}),
            ("/reindex", {"collection": "default"}),
            ("/reindex_all", {"collection": "default"}),
        ]
        for path, params in cases:
            with self.subTest(path=path):
                resp = self.client.get(path, params=params)
                self.assertEqual(resp.status_code, 405)

    def test_draft_path_traversal_is_blocked(self) -> None:
        resp = self.client.post(
            "/paper/load_draft",
            json={"collection": "default", "draft_id": "../../uploads/default/index"},
        )
        self.assertEqual(resp.status_code, 400)
        detail = str(resp.json().get("detail", ""))
        self.assertIn("draft_id", detail)

    def test_draft_crud_roundtrip(self) -> None:
        title = f"hardening-{uuid.uuid4().hex[:8]}"
        save_resp = self.client.post(
            "/paper/save_draft",
            json={
                "collection": "default",
                "title": title,
                "outline": "## Outline",
                "sections": {"Section A": "Content A"},
            },
        )
        self.assertEqual(save_resp.status_code, 200)
        save_data = save_resp.json()
        self.assertTrue(save_data.get("ok"))
        draft_id = save_data.get("draft_id")
        self.assertTrue(draft_id)

        load_resp = self.client.post(
            "/paper/load_draft",
            json={"collection": "default", "draft_id": draft_id},
        )
        self.assertEqual(load_resp.status_code, 200)
        draft = load_resp.json().get("draft", {})
        self.assertEqual(draft.get("draft_id"), draft_id)
        self.assertEqual(draft.get("title"), title)

        delete_resp = self.client.post(
            "/paper/delete_draft",
            json={"collection": "default", "draft_id": draft_id},
        )
        self.assertEqual(delete_resp.status_code, 200)
        self.assertTrue(delete_resp.json().get("ok"))

        load_after_delete = self.client.post(
            "/paper/load_draft",
            json={"collection": "default", "draft_id": draft_id},
        )
        self.assertEqual(load_after_delete.status_code, 404)

    def test_paper_synthesize_uses_mode_and_handles_none_distance(self) -> None:
        called_modes = []

        def fake_retrieve_hits(*, collection, query_text, mode, scope, doc_id, top_k):
            called_modes.append(mode)
            return (
                [
                    {
                        "doc_id": doc_id,
                        "filename": "doc-a.txt",
                        "page": 1,
                        "chunk": 0,
                        "section_path": "",
                        "text": "alpha",
                        "distance": None,
                    },
                    {
                        "doc_id": doc_id,
                        "filename": "doc-a.txt",
                        "page": 2,
                        "chunk": 1,
                        "section_path": "",
                        "text": "beta",
                        "distance": 0.42,
                    },
                ],
                {},
            )

        with patch.object(
            app_module,
            "load_index",
            return_value={"files": [{"doc_id": "doc-a", "status": "indexed"}]},
        ), patch.object(
            app_module, "retrieve_hits", side_effect=fake_retrieve_hits
        ), patch.object(
            app_module, "ollama_generate", return_value="ok"
        ):
            resp = self.client.post(
                "/paper/synthesize",
                json={
                    "collection": "default",
                    "question": "Q",
                    "mode": "tree_only",
                },
            )

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data.get("mode"), "tree_only")
        self.assertGreaterEqual(len(called_modes), 1)
        self.assertTrue(all(mode == "tree_only" for mode in called_modes))

    def test_paper_summary_all_uses_mode(self) -> None:
        called_modes = []

        def fake_retrieve_hits(*, collection, query_text, mode, scope, doc_id, top_k):
            called_modes.append(mode)
            return (
                [
                    {
                        "doc_id": doc_id,
                        "filename": "doc-b.txt",
                        "page": 1,
                        "chunk": 0,
                        "section_path": "",
                        "text": "summary text",
                        "distance": 0.1,
                    }
                ],
                {},
            )

        with patch.object(
            app_module,
            "load_index",
            return_value={
                "files": [
                    {"doc_id": "doc-1", "status": "indexed", "filename": "doc-1.txt"},
                    {"doc_id": "doc-2", "status": "indexed", "filename": "doc-2.txt"},
                ]
            },
        ), patch.object(
            app_module, "retrieve_hits", side_effect=fake_retrieve_hits
        ), patch.object(
            app_module, "ollama_generate", return_value="summary ok"
        ):
            resp = self.client.post(
                "/paper/summary_all",
                json={"collection": "default", "mode": "tree_only"},
            )

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get("ok"))
        self.assertEqual(data.get("mode"), "tree_only")
        self.assertGreaterEqual(len(called_modes), 1)
        self.assertTrue(all(mode == "tree_only" for mode in called_modes))

    def test_ask_blocks_ambiguous_scope_for_multi_docs(self) -> None:
        with patch.object(
            app_module,
            "load_index",
            return_value={
                "files": [
                    {"doc_id": "doc-1", "status": "indexed", "chunks": 10},
                    {"doc_id": "doc-2", "status": "indexed", "chunks": 12},
                ]
            },
        ):
            resp = self.client.post(
                "/ask",
                json={
                    "collection": "default",
                    "question": "该计划书的核心目标是什么？",
                    "scope": "all",
                    "mode": "vector",
                },
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get("ok"))
        self.assertEqual(data.get("debug", {}).get("reason"), "ambiguous_scope")
        self.assertIn("scope=doc", data.get("answer", ""))

    def test_tokenize_query_generates_chinese_key_terms(self) -> None:
        tokens = app_module.tokenize_query("该计划书的核心目标是什么")
        self.assertIn("核心", tokens)
        self.assertIn("目标", tokens)

    def test_ask_meta_question_short_circuits_before_retrieval(self) -> None:
        with patch.object(
            app_module, "load_index", return_value={"files": []}
        ), patch.object(
            app_module, "retrieve_hits", side_effect=AssertionError("should not retrieve")
        ):
            resp = self.client.post(
                "/ask",
                json={
                    "collection": "default",
                    "question": "你是什么",
                    "scope": "all",
                    "mode": "vector",
                },
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data.get("debug", {}).get("reason"), "meta_help")
        self.assertIn("本地 RAG 助手", data.get("answer", ""))

    def test_ask_meta_question_doc_scope_without_doc_id_is_allowed(self) -> None:
        with patch.object(
            app_module, "load_index", return_value={"files": []}
        ):
            resp = self.client.post(
                "/ask",
                json={
                    "collection": "default",
                    "question": "你是谁",
                    "scope": "doc",
                    "mode": "vector",
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json().get("debug", {}).get("reason"), "meta_help")

    def test_build_extractive_ask_answer_is_structured(self) -> None:
        answer = app_module.build_extractive_ask_answer(
            "核心目标是什么",
            [
                {
                    "doc_id": "d1",
                    "chunk": 0,
                    "section_path": "摘要",
                    "text": "本文的核心目标是建立高精度寿命预测模型，并降低推理成本。",
                    "distance": 0.1,
                },
                {
                    "doc_id": "d1",
                    "chunk": 1,
                    "section_path": "方法",
                    "text": "方法部分采用多类型数据融合和分层建模策略。",
                    "distance": 0.2,
                },
            ],
        )
        self.assertIn("根据已检索证据", answer)
        self.assertIn("[1]", answer)

    def test_export_markdown_uses_structured_template(self) -> None:
        with patch.object(
            app_module,
            "load_index",
            return_value={
                "files": [
                    {
                        "doc_id": "doc-1",
                        "filename": "sample.pdf",
                    }
                ]
            },
        ):
            resp = self.client.post(
                "/export/markdown",
                json={
                    "collection": "default",
                    "doc_id": "doc-1",
                    "content": "这是正文内容。",
                    "references": [
                        {
                            "i": 1,
                            "filename": "sample.pdf",
                            "page": 2,
                            "chunk": 8,
                            "section_path": "摘要 > 方法",
                        }
                    ],
                    "title": "导出质量测试",
                },
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertIn("# 导出质量测试", body)
        self.assertIn("## 导出信息", body)
        self.assertIn("## 正文", body)
        self.assertIn("| 编号 | 文件 | 页码 | Chunk | 章节路径 |", body)


if __name__ == "__main__":
    unittest.main()
