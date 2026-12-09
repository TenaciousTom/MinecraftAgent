import json
import unittest
from unittest.mock import patch

from minecraft_agent.agent import ConversationHistory, _ask_ollama, run_interactive


class ConversationHistoryTests(unittest.TestCase):
    def test_follow_up_request_includes_prior_completed_turn(self):
        requests = []
        responses = iter(("First answer.", "Second answer."))

        class FakeResponse:
            def __init__(self, content):
                self.content = content

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {"message": {"content": self.content, "tool_calls": []}}
                ).encode("utf-8")

        def fake_urlopen(request, timeout):
            requests.append(json.loads(request.data.decode("utf-8")))
            return FakeResponse(next(responses))

        history = ConversationHistory(max_turns=3)
        with patch(
            "minecraft_agent.agent.urllib.request.urlopen", side_effect=fake_urlopen
        ):
            self.assertEqual(_ask_ollama("First question", object(), history), "First answer.")
            self.assertEqual(_ask_ollama("Follow up", object(), history), "Second answer.")

        second_messages = requests[1]["messages"]
        self.assertEqual(
            [(message["role"], message.get("content")) for message in second_messages[-3:]],
            [
                ("user", "First question"),
                ("assistant", "First answer."),
                ("user", "Follow up"),
            ],
        )
        self.assertEqual(len(history.turns), 2)

    def test_history_is_bounded_and_trims_only_complete_turns(self):
        history = ConversationHistory(max_turns=2)
        for number in range(3):
            history.add_completed_turn(
                [
                    {"role": "user", "content": f"question {number}"},
                    {
                        "role": "assistant",
                        "tool_calls": [{"function": {"name": "get_server_health"}}],
                    },
                    {"role": "tool", "content": f"result {number}"},
                    {"role": "assistant", "content": f"answer {number}"},
                ]
            )

        messages = history.messages()
        self.assertEqual(len(history.turns), 2)
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(
            [message.get("content") for message in messages if message["role"] == "user"],
            ["question 1", "question 2"],
        )
        self.assertEqual(
            [message.get("content") for message in messages if message["role"] == "tool"],
            ["result 1", "result 2"],
        )
        with self.assertRaises(ValueError):
            history.add_completed_turn(
                [
                    {"role": "user", "content": "incomplete"},
                    {"role": "assistant", "tool_calls": []},
                ]
            )


class InteractiveLoopTests(unittest.TestCase):
    def test_ftb_deploy_command_uses_direct_console_flow_not_ollama(self):
        inputs = iter(("/deploy-ftb 1.2.0 1003", "quit"))
        outputs = []
        with patch(
            "minecraft_agent.agent.deploy_ftb_evolution2_update",
            return_value={"success": False, "cancelled": True},
        ) as deploy, patch("minecraft_agent.agent._ask_ollama") as ask:
            result = run_interactive(
                object(),
                input_fn=lambda prompt: next(inputs),
                output_fn=outputs.append,
            )

        self.assertEqual(result, 0)
        deploy.assert_called_once()
        self.assertEqual(deploy.call_args.args, ("1.2.0", 1003))
        ask.assert_not_called()
        self.assertIn("cancelled", outputs[-1])

    def test_ftb_deploy_runtime_failure_is_reported_without_ollama_fallback(self):
        inputs = iter(("/deploy-ftb 1.2.0 1003", "quit"))
        errors = []
        with patch(
            "minecraft_agent.agent.deploy_ftb_evolution2_update",
            side_effect=RuntimeError("adapter unavailable"),
        ), patch("minecraft_agent.agent._ask_ollama") as ask:
            result = run_interactive(
                object(),
                input_fn=lambda prompt: next(inputs),
                error_fn=errors.append,
            )

        self.assertEqual(result, 0)
        self.assertEqual(errors, ["Error: adapter unavailable"])
        ask.assert_not_called()

    def test_help_clear_exit_and_follow_up_history(self):
        inputs = iter(
            (
                "/help",
                "first question",
                "follow up",
                "/clear",
                "fresh question",
                "exit",
            )
        )
        outputs = []
        errors = []
        observed_histories = []

        def ask(question, adapter, history):
            observed_histories.append(
                (question, [message.copy() for message in history.messages()])
            )
            history.add_completed_turn(
                [
                    {"role": "user", "content": question},
                    {"role": "assistant", "content": f"answer to {question}"},
                ]
            )
            return f"answer to {question}"

        with patch("minecraft_agent.agent._ask_ollama", side_effect=ask):
            result = run_interactive(
                object(),
                input_fn=lambda prompt: next(inputs),
                output_fn=outputs.append,
                error_fn=errors.append,
            )

        self.assertEqual(result, 0)
        self.assertIn("/clear", outputs[1])
        self.assertIn("Conversation history cleared.", outputs)
        self.assertEqual(errors, [])
        self.assertEqual(
            observed_histories[1][1][-2:],
            [
                {"role": "user", "content": "first question"},
                {"role": "assistant", "content": "answer to first question"},
            ],
        )
        fresh_history = observed_histories[2][1]
        self.assertEqual(len(fresh_history), 1)
        self.assertEqual(fresh_history[0]["role"], "system")

    def test_eof_and_ctrl_c_exit_gracefully(self):
        outputs = []
        self.assertEqual(
            run_interactive(
                object(),
                input_fn=lambda prompt: (_ for _ in ()).throw(EOFError()),
                output_fn=outputs.append,
            ),
            0,
        )
        self.assertEqual(outputs[-1], "")

        outputs.clear()
        self.assertEqual(
            run_interactive(
                object(),
                input_fn=lambda prompt: (_ for _ in ()).throw(KeyboardInterrupt()),
                output_fn=outputs.append,
            ),
            0,
        )
        self.assertIn("stopped", outputs[-1].lower())

    def test_ctrl_c_during_request_preserves_history_and_allows_exit(self):
        inputs = iter(("interrupted question", "quit"))
        outputs = []
        errors = []
        history = ConversationHistory()

        with patch(
            "minecraft_agent.agent._ask_ollama",
            side_effect=KeyboardInterrupt,
        ):
            result = run_interactive(
                object(),
                input_fn=lambda prompt: next(inputs),
                output_fn=outputs.append,
                error_fn=errors.append,
                history=history,
            )

        self.assertEqual(result, 0)
        self.assertEqual(history.turns, [])
        self.assertIn("history unchanged", outputs[-1])
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
