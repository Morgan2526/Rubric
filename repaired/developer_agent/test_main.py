import unittest
from unittest.mock import Mock

from main import main


class DeveloperAgentTest(unittest.TestCase):
    def test_one_shot_uses_local_chat_message(self):
        request = Mock(side_effect=[{"model_info": {"architecture": "qwen3"}},
                                    {"message": {"content": "Use unittest."}}])
        write = Mock()
        self.assertEqual(main(["How do I test this?"], request=request, write=write), 0)
        write.assert_called_once_with("Use unittest.")
        path, payload, port = request.call_args.args
        self.assertEqual((path, payload["model"], port), ("/api/chat", "qwen3:8b", 11434))
        self.assertIn({"role":"user","content":"How do I test this?"}, payload["messages"])

    def test_empty_input_and_exit_make_no_chat_request(self):
        request = Mock(return_value={"model_info": {"architecture":"qwen3"}})
        self.assertEqual(main([], request=request, read=Mock(side_effect=["", "exit"])), 0)
        self.assertEqual(request.call_count, 1)

    def test_missing_or_remote_model_reports_failure(self):
        for result in ({}, {"model_info":{"architecture":"qwen3"}, "remote_host":"cloud"}):
            request = Mock(return_value=result)
            self.assertEqual(main(["hello"], request=request, write=Mock()), 1)
            self.assertEqual(request.call_count, 1)

    def test_runtime_disconnected(self):
        self.assertEqual(main(["hello"], request=Mock(side_effect=ConnectionError()), write=Mock()), 1)
