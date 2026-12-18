"""Daily wager note: Gemini is optional, and the intro box stays short."""

import os
import re
import unittest
from unittest.mock import Mock, patch

import requests

import wager_note


def _frame(records):
	class Frame(object):
		def __init__(self, rows):
			self._rows = rows

		def __getitem__(self, key):
			return [row[key] for row in self._rows]

		def iterrows(self):
			for index, row in enumerate(self._rows):
				yield index, row

	return Frame(records)


def _rankings():
	names = ["Duke", "UConn", "Houston", "Arizona", "Florida", "Tennessee", "Iowa State", "Auburn", "Gonzaga", "Alabama"]
	names += ["Team {0}".format(i) for i in range(11, 101)]
	return _frame([{"Team": name, "Elo Rating": 2000 - i, "7 Day Change": 0} for i, name in enumerate(names)])


def _game(away, home, live, model=3.0, gap=1.0, neutral=0, away_prob="40%", home_prob="60%"):
	return {
		"Neutral": neutral,
		"Away": away,
		"Away Win Prob.": away_prob,
		"Away Pred. Spread": model,
		"Live Away Spread": live,
		"Home": home,
		"Home Win Prob.": home_prob,
		"Home Pred. Spread": -model if isinstance(model, float) else "",
		"Abs. Pred. Diff.": gap,
	}


def _ok_response(text="Duke at UConn is the game to watch.", finish="STOP"):
	response = Mock()
	response.status_code = 200
	response.json.return_value = {
		"candidates": [{
			"finishReason": finish,
			"content": {"parts": [{"text": text}]},
		}]
	}
	return response


class IntroTests(unittest.TestCase):
	def test_markdown_is_only_the_linked_sentence_without_a_note(self):
		text = wager_note.intro_markdown(None)
		self.assertIn("[college-basketball-elo](https://github.com/grdavis/college-basketball-elo)", text)
		self.assertIn(wager_note.INTRO_SENTENCE.replace("college-basketball-elo", "[college-basketball-elo](https://github.com/grdavis/college-basketball-elo)"), text)
		self.assertNotIn("ELO rating methodology", text)
		self.assertNotIn("Teams with *", text)
		self.assertNotIn("abbreviations", text)

	def test_markdown_puts_the_note_under_the_sentence(self):
		text = wager_note.intro_markdown("Watch Duke at UConn.")
		sentence_at = text.find("repository on GitHub")
		note_at = text.find("Watch Duke at UConn.")
		self.assertGreater(note_at, sentence_at)

	def test_html_box_keeps_the_sentence_as_a_repo_link(self):
		page = wager_note.intro_box_html(None)
		visible = re.sub(r"<[^>]+>", "", page)
		self.assertIn(wager_note.INTRO_SENTENCE, " ".join(visible.split()))
		self.assertIn('href="https://github.com/grdavis/college-basketball-elo"', page)
		self.assertEqual(page.count("<p>"), 1)
		self.assertNotIn("ELO rating methodology", page)
		self.assertNotIn("Interactive features", page)
		self.assertNotIn("Teams with *", page)

	def test_html_box_escapes_the_note_under_the_sentence(self):
		page = wager_note.intro_box_html('A <script>alert("x")</script> take.')
		self.assertLess(page.find("college-basketball-elo"), page.find("&lt;script&gt;"))
		self.assertNotIn("<script>", page)

	def test_html_box_puts_a_bullet_list_under_the_prose(self):
		note = (
			"Two spots stand out.\n\n"
			"- Iowa State vs Tennessee: Vegas Iowa State -3.5, model Iowa State +2.2. Take Tennessee.\n"
			"- Michigan vs Miami: Vegas Michigan +2.5, model Michigan -6.2. Take Michigan.\n"
		)
		page = wager_note.intro_box_html(note)
		self.assertEqual(page.count("<li>"), 2)
		self.assertLess(page.find("Two spots stand out."), page.find("<ul>"))
		self.assertLess(page.find("<ul>"), page.find("Take Tennessee"))
		self.assertIn("Take Tennessee", page)
		self.assertNotIn("keep it close", page)

	def test_calibration_line_stays_out_of_the_wager_note(self):
		page = wager_note.intro_box_html("Watch Duke at UConn.")
		self.assertNotIn(wager_note.CALIBRATION_SENTENCE, page)
		line = wager_note.calibration_html()
		self.assertIn("15% of the time", line)
		self.assertIn("84% at 80% to 90%", line)
		self.assertIn("under 15", line)
		self.assertNotIn("Take ", line)
		self.assertNotIn("No side", line)
		self.assertNotIn("Duke", line)

	def test_html_box_escapes_a_bullet_and_keeps_braces(self):
		page = wager_note.intro_box_html('A look.\n- <script>alert(1)</script> gap {model}')
		self.assertIn("&lt;script&gt;", page)
		self.assertNotIn("<script>", page)
		self.assertIn("{model}", page)


class GeminiCallTests(unittest.TestCase):
	def setUp(self):
		self._saved = {
			key: os.environ.get(key)
			for key in ("GEMINI_API_KEY", "GEMINI_MODELS", "GEMINI_MODEL", "GEMINI_HTTP_TIMEOUT_MS")
		}
		os.environ["GEMINI_API_KEY"] = "super-secret-key"
		os.environ.pop("GEMINI_MODELS", None)
		os.environ.pop("GEMINI_MODEL", None)
		os.environ.pop("GEMINI_HTTP_TIMEOUT_MS", None)

	def tearDown(self):
		for key, value in self._saved.items():
			if value is None:
				os.environ.pop(key, None)
			else:
				os.environ[key] = value

	def _slate(self):
		return _frame([
			_game("Duke", "UConn", live=-2.0, model=-1.5, gap=0.5, neutral=1, away_prob="48%", home_prob="52%"),
			# Under 15, so a live spread still reaches the model. The cap test covers 15.
			_game("Southern", "Nebraska", live=10.0, model=4.0, gap=6.0),
			_game("Memphis", "Penn State", live="NL", model=-0.4, gap="N/A"),
		])

	@patch("wager_note.time.sleep")
	@patch("wager_note.requests.post")
	def test_key_goes_in_the_header_and_not_the_url_or_logs(self, post, _sleep):
		post.return_value = _ok_response()
		with patch("sys.stdout") as stdout:
			note = wager_note.write_daily_note(self._slate(), _rankings(), "2026-11-26")
			logged = "".join(call.args[0] for call in stdout.write.call_args_list)
		self.assertEqual(note, "Duke at UConn is the game to watch.")
		url = post.call_args.args[0]
		headers = post.call_args.kwargs["headers"]
		prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
		self.assertIn("gemini-flash-latest", url)
		self.assertNotIn("super-secret-key", url)
		self.assertEqual(headers["x-goog-api-key"], "super-secret-key")
		self.assertNotIn("super-secret-key", logged)
		self.assertNotIn("super-secret-key", prompt)
		self.assertIn("not a hard filter", prompt)
		self.assertIn("Duke", prompt)
		self.assertIn("Southern", prompt)
		self.assertNotIn("Memphis", prompt)
		self.assertNotIn("Penn State", prompt)

	@patch("wager_note.requests.post")
	def test_missing_key_skips_the_call(self, post):
		os.environ.pop("GEMINI_API_KEY", None)
		note = wager_note.write_daily_note(self._slate(), _rankings(), "2026-11-26")
		self.assertIsNone(note)
		post.assert_not_called()

	@patch("wager_note.requests.post")
	def test_no_live_spreads_skips_the_call(self, post):
		slate = _frame([_game("Memphis", "Penn State", live="NL")])
		note = wager_note.write_daily_note(slate, _rankings(), "2026-11-26")
		self.assertIsNone(note)
		post.assert_not_called()

	@patch("wager_note.time.sleep")
	@patch("wager_note.requests.post")
	def test_transient_failure_falls_back_to_flash_lite(self, post, _sleep):
		failed = Mock(status_code=503)
		post.side_effect = [failed, failed, _ok_response("A shorter slate today.")]
		note = wager_note.write_daily_note(self._slate(), _rankings(), "2026-11-26")
		self.assertEqual(note, "A shorter slate today.")
		urls = [call.args[0] for call in post.call_args_list]
		self.assertEqual(len(urls), 3)
		self.assertIn("gemini-flash-lite-latest", urls[-1])

	@patch("wager_note.time.sleep")
	@patch("wager_note.requests.post")
	def test_request_error_returns_none(self, post, _sleep):
		post.side_effect = requests.ConnectionError("network down")
		with patch("sys.stdout") as stdout:
			note = wager_note.write_daily_note(self._slate(), _rankings(), "2026-11-26")
			logged = "".join(call.args[0] for call in stdout.write.call_args_list)
		self.assertIsNone(note)
		self.assertNotIn("super-secret-key", logged)
		self.assertIn("ConnectionError", logged)

	@patch("wager_note.requests.post")
	def test_rejected_key_does_not_try_the_fallback_model(self, post):
		post.return_value = Mock(status_code=401)
		note = wager_note.write_daily_note(self._slate(), _rankings(), "2026-11-26")
		self.assertIsNone(note)
		self.assertEqual(post.call_count, 1)

	@patch("wager_note.requests.post")
	def test_model_override_uses_gemini_models(self, post):
		os.environ["GEMINI_MODELS"] = "gemini-2.5-flash"
		post.return_value = _ok_response()
		wager_note.write_daily_note(self._slate(), _rankings(), "2026-11-26")
		self.assertIn("gemini-2.5-flash", post.call_args.args[0])
		self.assertNotIn("gemini-flash-latest", post.call_args.args[0])

	@patch("wager_note.requests.post")
	def test_iowa_state_row_fades_iowa_state(self, post):
		post.return_value = _ok_response("Two spots.\n\n- Take Tennessee.")
		slate = _frame([
			_game("Iowa State", "Tennessee", live=-3.5, model=2.2, gap=5.7, neutral=1, away_prob="42%", home_prob="58%"),
		])
		wager_note.write_daily_note(slate, _rankings(), "2026-11-26")
		prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
		row = [line for line in prompt.splitlines() if line.startswith("Iowa State |")][0]
		self.assertIn(
			"Iowa State vs Tennessee: Vegas Iowa State -3.5, model Iowa State +2.2. Take Tennessee.",
			row,
		)
		self.assertNotIn("favors", row)
		self.assertNotIn("likes Iowa State", row)
		self.assertNotIn("keep it close", row)
		self.assertIn(wager_note.SIGN_EXAMPLE, prompt)
		self.assertIn("one or two sentences of prose, then a bulleted list", prompt)
		self.assertIn("No sentences inside the bullet about who is favored.", prompt)
		self.assertIn(
			"A model number more positive than the Vegas number means the model likes the away team less than the market "
			"(fade the away team / take the home team).",
			prompt,
		)
		self.assertIn(
			'Do not say "keep it close" unless the model spread is closer to zero than Vegas AND you name the side that implies.',
			prompt,
		)
		lower = prompt.lower()
		start = 0
		found = 0
		while True:
			at = lower.find("likes iowa state", start)
			if at < 0:
				break
			found += 1
			window = lower[max(0, at - 48):at]
			self.assertIn("do not", window)
			start = at + 1
		self.assertGreater(found, 0)

	@patch("wager_note.requests.post")
	def test_fifteen_point_spreads_are_absent_from_the_bullets(self, post):
		post.return_value = _ok_response(
			"Two calls.\n\n"
			"- Iowa State vs Tennessee: Vegas Iowa State -3.5, model Iowa State +2.2. Take Tennessee.\n"
			"- Grambling vs New Orleans: Vegas Grambling +15, model Grambling +2. Take New Orleans.\n"
			"- Longwood vs George Mason: Vegas Longwood +4, model Longwood -15. Take Longwood.\n"
			"- High Point vs Purdue: Vegas High Point -14.5, model High Point +3. Take Purdue.\n"
		)
		slate = _frame([
			_game("Iowa State", "Tennessee", live=-3.5, model=2.2, gap=5.7, neutral=1, away_prob="42%", home_prob="58%"),
			_game("Grambling", "New Orleans", live=15, model=2.0, gap=13),
			_game("Longwood", "George Mason", live=4, model=-15, gap=19),
			_game("High Point", "Purdue", live=-14.5, model=3, gap=17.5),
		])
		note = wager_note.write_daily_note(slate, _rankings(), "2026-11-26")
		bullets = [line.strip() for line in note.splitlines() if line.strip().startswith("-")]
		joined = "\n".join(bullets)
		self.assertIn(
			"Iowa State vs Tennessee: Vegas Iowa State -3.5, model Iowa State +2.2. Take Tennessee.",
			joined,
		)
		self.assertIn("High Point vs Purdue", joined)
		self.assertNotIn("Grambling", joined)
		self.assertNotIn("New Orleans", joined)
		self.assertNotIn("Longwood", joined)
		self.assertNotIn("George Mason", joined)
		prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
		self.assertNotIn("Grambling", prompt)
		self.assertNotIn("New Orleans", prompt)
		self.assertNotIn("Longwood", prompt)
		self.assertNotIn("George Mason", prompt)
		self.assertIn("High Point", prompt)
		self.assertIn(
			"do not highlight any game where the absolute Vegas spread is 15 or more, "
			"or the absolute model predicted spread is 15 or more",
			prompt,
		)
		self.assertIn("A game at exactly 15 is out.", prompt)
		self.assertIn("must be a bullet", prompt)
		self.assertIn("No backticks.", prompt)
		self.assertNotIn("Copy the Bullet column exactly", prompt)

	@patch("wager_note.requests.post")
	def test_broken_bullet_fragment_is_not_published(self, post):
		post.return_value = _ok_response(
			"). Bullet: `Le Moyne vs Fairfield: Vegas Le Moyne +6.5, model Le Moyne +12.7."
		)
		slate = _frame([
			_game("Le Moyne", "Fairfield", live=6.5, model=12.7, gap=6.2),
			_game("Duke", "UConn", live=-2.0, model=-1.5, gap=0.5, neutral=1),
		])
		note = wager_note.write_daily_note(slate, _rankings(), "2026-12-13")
		self.assertIsNone(note)

	@patch("wager_note.requests.post")
	def test_fragment_is_dropped_and_a_real_bullet_is_kept(self, post):
		post.return_value = _ok_response(
			"One game is worth a look.\n"
			"- Duke vs UConn: Vegas Duke -2, model Duke -1.5. Take UConn.\n"
			"). Bullet: `Le Moyne vs Fairfield: Vegas Le Moyne +6.5, model Le Moyne +12.7."
		)
		slate = _frame([
			_game("Le Moyne", "Fairfield", live=6.5, model=12.7, gap=6.2),
			_game("Duke", "UConn", live=-2.0, model=-1.5, gap=0.5, neutral=1),
		])
		note = wager_note.write_daily_note(slate, _rankings(), "2026-12-13")
		self.assertIn("One game is worth a look.", note)
		self.assertIn("Duke vs UConn: Vegas Duke -2, model Duke -1.5. No side.", note)
		self.assertNotIn("Take UConn", note)
		self.assertNotIn("Le Moyne", note)
		self.assertNotIn("Bullet", note)

	@patch("wager_note.requests.post")
	def test_only_fifteen_point_games_skips_the_call(self, post):
		slate = _frame([
			_game("Grambling", "New Orleans", live=-15, model=2),
			_game("Longwood", "George Mason", live=3, model=15),
		])
		note = wager_note.write_daily_note(slate, _rankings(), "2026-11-26")
		self.assertIsNone(note)
		post.assert_not_called()


class SideReadingTests(unittest.TestCase):
	def test_fifteen_is_out_and_under_fifteen_is_not(self):
		self.assertTrue(wager_note.spread_blocked(2.0, 15))
		self.assertTrue(wager_note.spread_blocked(2.0, -15))
		self.assertTrue(wager_note.spread_blocked(15, 3))
		self.assertTrue(wager_note.spread_blocked(-15, 3))
		self.assertFalse(wager_note.spread_blocked(2.2, -3.5))
		self.assertFalse(wager_note.spread_blocked(3, -14.5))
		self.assertFalse(wager_note.spread_blocked(-14.9, 2))

	def test_iowa_state_plus_2_2_versus_vegas_minus_3_5_takes_tennessee(self):
		self.assertEqual(wager_note.side_call(2.2, -3.5), "home")
		text = wager_note.describe_side("Iowa State", "Tennessee", 2.2, -3.5)
		self.assertEqual(
			text,
			"Iowa State vs Tennessee: Vegas Iowa State -3.5, model Iowa State +2.2. Take Tennessee.",
		)
		self.assertNotIn("likes Iowa State", text)
		self.assertNotIn("keep it close", text)
		self.assertNotIn("favors", text)

	def test_michigan_minus_6_2_versus_vegas_plus_2_5_takes_michigan(self):
		self.assertEqual(wager_note.side_call(-6.2, 2.5), "away")
		text = wager_note.describe_side("Michigan", "Miami", -6.2, 2.5)
		self.assertEqual(
			text,
			"Michigan vs Miami: Vegas Michigan +2.5, model Michigan -6.2. Take Michigan.",
		)
		self.assertNotIn("favors", text)

	def test_more_negative_model_number_takes_the_away_team(self):
		self.assertEqual(wager_note.side_call(-3.5, 2.2), "away")
		text = wager_note.describe_side("Iowa State", "Tennessee", -3.5, 2.2)
		self.assertEqual(
			text,
			"Iowa State vs Tennessee: Vegas Iowa State +2.2, model Iowa State -3.5. Take Iowa State.",
		)
		self.assertNotIn("favors", text)

	def test_same_favorite_but_shorter_model_number_fades_that_favorite(self):
		# Model has the away team favored by 1; Vegas has them favored by 6.
		# -1 is more positive than -6, so fade the away team.
		self.assertEqual(wager_note.side_call(-1.0, -6.0), "home")
		text = wager_note.describe_side("Iowa State", "Tennessee", -1.0, -6.0)
		self.assertEqual(
			text,
			"Iowa State vs Tennessee: Vegas Iowa State -6, model Iowa State -1. Take Tennessee.",
		)
		self.assertNotIn("keep it close", text)
		self.assertNotIn("likes Iowa State", text)
		self.assertNotIn("favors", text)

	def test_gap_under_3_is_no_side_and_exactly_3_can_still_be_a_side(self):
		self.assertEqual(wager_note.side_call(-1.0, -3.9), "none")
		text = wager_note.describe_side("Green Bay", "North Dakota", 2.9, 0.0)
		self.assertEqual(
			text,
			"Green Bay vs North Dakota: Vegas Green Bay +0, model Green Bay +2.9. No side.",
		)
		self.assertNotIn("Take ", text)
		self.assertEqual(wager_note.side_call(0.0, -3.0), "home")
		called = wager_note.describe_side("Manhattan", "Wagner", 0.0, -3.0)
		self.assertIn("Take Wagner.", called)


if __name__ == "__main__":
	unittest.main()
