"""Optional daily note for the GitHub Pages predictions page.

Asks Gemini which games are worth considering a wager on. A missing API key
or any failed call returns None so the daily job still publishes the page.

This follows grdavis/transcript-summarizer: secret GEMINI_API_KEY, optional
GEMINI_MODELS / GEMINI_MODEL, and the same default model aliases
(gemini-flash-latest, then gemini-flash-lite-latest). That repo calls
google.genai. The daily workflow here is pinned to Python 3.8.15, and
google-genai 2.10.0 requires Python >= 3.10, so this module posts to the
same generateContent REST method with requests. The key is sent in the
x-goog-api-key header and is never printed.
"""

import html
import os
import re
import time
from urllib.parse import quote

import requests

REPO_URL = "https://github.com/grdavis/college-basketball-elo"
INTRO_SENTENCE = (
	"Check out the full college-basketball-elo repository on GitHub to see methodology and more."
)

# Same aliases transcript-summarizer uses when GEMINI_MODELS is unset.
DEFAULT_MODELS = ("gemini-flash-latest", "gemini-flash-lite-latest")
# Short note, so cap the HTTP call well under the Actions job limit.
DEFAULT_HTTP_TIMEOUT_MS = 60000
MAX_ATTEMPTS = 2
# A sentence or two plus a short bullet list, not a dump of the slate.
MAX_NOTE_CHARS = 2000
# Absolute away-team spread at or above this is not a wager note game.
# Exactly 15 is out. Under 15 can still be called.
MAX_ABS_SPREAD = 15
# A model-versus-Vegas gap under this is not a side. Exactly 3 can still be called.
MIN_SIDE_GAP = 3
# Walk-forward home-win rates on games the page would show (both spreads under 15),
# 2013-14 through the 2026-12-17 log. Bins of 10 points. Empty outside 10% to 90%
# because a spread under 15 cannot display those home win probabilities.
CALIBRATION_SENTENCE = (
	"On past games this page would have shown, both the model spread and the Vegas spread under 15, "
	"from the 2013-14 season through December 17, 2026, the home team won 15% of the time when that page showed a 10% to 20% chance, "
	"23% at 20% to 30%, 34% at 30% to 40%, 45% at 40% to 50%, 53% at 50% to 60%, 64% at 60% to 70%, "
	"74% at 70% to 80%, and 84% at 80% to 90%, which is the range a spread under 15 can display."
)
# Worked example for the away-team spread sign. Kept in the prompt so a
# +2.2 model number against a -3.5 Vegas number is fading the away team.
SIGN_EXAMPLE = (
	"Iowa State at Tennessee, neutral: model away spread +2.2 "
	"(Iowa State is a 2.2 underdog; model likes Tennessee by 2.2). "
	"Vegas away spread -3.5 (market has Iowa State laying 3.5). "
	"The model is fading Iowa State relative to the market."
)
TRANSIENT_STATUS = {408, 429, 500, 502, 503, 504}
# A published bullet is one plain line: matchup, both spreads, and the rec.
# Anything else, including a cut-off "Bullet: `..." fragment, is not a bullet.
_BULLET_LINE = re.compile(
	r"^.+ vs .+: Vegas .+ [+-]\d+(?:\.\d+)?, model .+ [+-]\d+(?:\.\d+)?\. (?:Take .+|No side)\.$"
)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{0}:generateContent"


def intro_markdown(daily_note=None):
	"""Intro block for docs/index.md, with the repo name linked."""
	sentence = (
		"Check out the full [college-basketball-elo]({0}) repository on GitHub to see methodology and more."
	).format(REPO_URL)
	parts = [sentence]
	note = (daily_note or "").strip()
	if note:
		parts.append(note)
	return "\n\n".join(parts) + "\n\n"


def intro_box_html(daily_note=None):
	"""Blue intro box: the repo sentence, then prose and a scannable list."""
	sentence = (
		'Check out the full <a href="{0}">college-basketball-elo</a> repository on GitHub to see methodology and more.'
	).format(REPO_URL)
	parts = ["<p>" + sentence + "</p>"]
	parts.extend(_note_html_parts(daily_note))
	inner = "\n        ".join(parts)
	return "    <div class=\"info\">\n        " + inner + "\n    </div>"


def calibration_html():
	"""One sentence under the predictions table. Separate from the wager note."""
	return '<p class="calibration">' + html.escape(CALIBRATION_SENTENCE) + "</p>"


def _bullet_item(line):
	if line.startswith("- ") or line.startswith("* ") or line.startswith("• "):
		return line[2:].strip()
	return None


def _note_html_parts(daily_note):
	"""Turn a prose-plus-bullets note into paragraphs and a ul.

	User text is concatenated, not passed through str.format, so a brace in
	a bullet cannot break the page.
	"""
	note = (daily_note or "").strip()
	if not note:
		return []
	parts = []
	paragraph = []
	items = []

	def flush_paragraph():
		text = " ".join(piece.strip() for piece in paragraph if piece.strip())
		del paragraph[:]
		if text:
			parts.append("<p>" + html.escape(text) + "</p>")

	def flush_items():
		if not items:
			return
		lis = "\n            ".join("<li>" + html.escape(item) + "</li>" for item in items)
		parts.append("<ul>\n            " + lis + "\n        </ul>")
		del items[:]

	for line in note.replace("\r\n", "\n").split("\n"):
		bullet = _bullet_item(line.strip())
		if bullet is not None:
			flush_paragraph()
			items.append(bullet)
			continue
		if not line.strip():
			flush_paragraph()
			flush_items()
			continue
		flush_items()
		paragraph.append(line.strip())
	flush_paragraph()
	flush_items()
	return parts


def write_daily_note(predictions_df, rankings_df, date_str=None):
	"""Return a short wager note, or None when there is nothing to publish.

	Never raises. The daily job publishes the page either way.
	"""
	try:
		return _write_daily_note(predictions_df, rankings_df, date_str)
	except Exception as exc:
		print("Daily wager note skipped: {0}".format(type(exc).__name__))
		return None


def _write_daily_note(predictions_df, rankings_df, date_str):
	api_key = os.environ.get("GEMINI_API_KEY", "").strip()
	if not api_key:
		print("Daily wager note skipped: GEMINI_API_KEY is not set")
		return None

	ranks = _rank_lookup(rankings_df)
	game_lines, blocked, close = _games_table(predictions_df, ranks)
	if not game_lines:
		if blocked:
			print("Daily wager note skipped: no games under a {0}-point spread".format(MAX_ABS_SPREAD))
		else:
			print("Daily wager note skipped: no games with a live spread")
		return None

	prompt = _prompt(date_str, _top10_line(rankings_df), game_lines)
	text = _generate(prompt, api_key)
	if not text:
		print("Daily wager note skipped: Gemini call failed")
		return None
	note = _rewrite_close_bullets(_drop_blocked_bullets(_clean_note(text), blocked), close)
	if not note:
		print("Daily wager note skipped: model text was not a usable note")
		return None
	print("Daily wager note added ({0} characters)".format(len(note)))
	return note


def _model_list():
	raw = os.environ.get("GEMINI_MODELS", "").strip()
	if raw:
		models = [part.strip() for part in raw.split(",") if part.strip()]
		if models:
			return models
	legacy = os.environ.get("GEMINI_MODEL", "").strip()
	if legacy:
		return [legacy]
	return list(DEFAULT_MODELS)


def _timeout_seconds():
	raw = os.environ.get("GEMINI_HTTP_TIMEOUT_MS", "").strip()
	if not raw:
		return DEFAULT_HTTP_TIMEOUT_MS / 1000.0
	try:
		timeout_ms = int(raw)
	except ValueError:
		print("Daily wager note: ignoring invalid GEMINI_HTTP_TIMEOUT_MS")
		return DEFAULT_HTTP_TIMEOUT_MS / 1000.0
	if timeout_ms <= 0:
		print("Daily wager note: ignoring invalid GEMINI_HTTP_TIMEOUT_MS")
		return DEFAULT_HTTP_TIMEOUT_MS / 1000.0
	return timeout_ms / 1000.0


def _endpoint(model):
	return _ENDPOINT.format(quote(model, safe=""))


def _generate(prompt, api_key):
	headers = {
		"Content-Type": "application/json",
		"x-goog-api-key": api_key,
	}
	body = {
		"contents": [{"role": "user", "parts": [{"text": prompt}]}],
		"generationConfig": {"temperature": 0.2, "maxOutputTokens": 800},
	}
	timeout = _timeout_seconds()
	models = _model_list()
	for index, model in enumerate(models):
		for attempt in range(1, MAX_ATTEMPTS + 1):
			print("Daily wager note: requesting {0} (attempt {1})".format(model, attempt))
			try:
				response = requests.post(
					_endpoint(model),
					headers=headers,
					json=body,
					timeout=timeout,
				)
			except requests.RequestException as exc:
				print("Daily wager note: {0} hit {1}".format(model, type(exc).__name__))
				if attempt < MAX_ATTEMPTS:
					time.sleep(2 * attempt)
					continue
				break
			if response.status_code == 200:
				try:
					payload = response.json()
				except ValueError:
					print("Daily wager note: {0} returned a non-JSON response".format(model))
					break
				text, finish = _text_from_response(payload)
				if text:
					if finish == "MAX_TOKENS":
						text = _drop_incomplete_tail(text)
					return text
				print("Daily wager note: {0} returned an empty response".format(model))
				break
			print("Daily wager note: {0} returned HTTP {1}".format(model, response.status_code))
			if response.status_code in (401, 403):
				return None
			if response.status_code not in TRANSIENT_STATUS or attempt >= MAX_ATTEMPTS:
				break
			time.sleep(2 * attempt)
		if index + 1 < len(models):
			print("Daily wager note: falling back to {0}".format(models[index + 1]))
	return None


def _text_from_response(payload):
	candidates = payload.get("candidates") or []
	if not candidates or not isinstance(candidates[0], dict):
		return None, None
	candidate = candidates[0]
	finish = candidate.get("finishReason")
	content = candidate.get("content") or {}
	parts = content.get("parts") or []
	chunks = []
	for part in parts:
		if isinstance(part, dict) and part.get("text"):
			chunks.append(part["text"])
	text = "".join(chunks).strip()
	return (text or None), finish


def _clean_note(text):
	if not text:
		return None
	cleaned = _strip_fences(text.replace("\r\n", "\n").strip())
	lowered = cleaned.lower()
	for label in ("daily note:", "wager note:", "note:"):
		if lowered.startswith(label):
			cleaned = cleaned[len(label):].strip()
			break
	if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in "\"'":
		cleaned = cleaned[1:-1].strip()
	if len(cleaned) > MAX_NOTE_CHARS:
		cleaned = _cap_note(cleaned)
	return _usable_note(cleaned)


def _usable_note(text):
	"""Keep a sentence and complete bullets. Drop a broken fragment.

	The page was publishing a cut-off line that started with "). Bullet: `"
	and never reached a recommendation. That is not a note.
	"""
	if not text:
		return None
	kept = []
	for line in text.replace("\r\n", "\n").split("\n"):
		raw = line.strip()
		if not raw:
			continue
		item = _bullet_item(raw)
		if item is not None:
			if _bullet_line_ok(item):
				kept.append("- " + item)
			continue
		if _prose_line_ok(raw):
			kept.append(raw)
	cleaned = "\n".join(kept).strip()
	return cleaned or None


def _bullet_line_ok(item):
	if "`" in item or "Bullet" in item:
		return False
	return _BULLET_LINE.match(item) is not None


def _prose_line_ok(line):
	"""A real sentence. A fragment that starts with punctuation is not one."""
	if "`" in line or "Bullet" in line:
		return False
	if not line[0].isalpha():
		return False
	return line[-1] in ".?!"


def _strip_fences(text):
	stripped = text.strip()
	if not stripped.startswith("```"):
		return stripped
	lines = stripped.split("\n")
	if lines and lines[0].startswith("```"):
		lines = lines[1:]
	if lines and lines[-1].strip().startswith("```"):
		lines = lines[:-1]
	return "\n".join(lines).strip()


def _cap_note(text):
	clipped = text[:MAX_NOTE_CHARS]
	newline = clipped.rfind("\n")
	if newline >= 40:
		return clipped[:newline].strip()
	return _trim_to_sentence(clipped)


def _drop_incomplete_tail(text):
	"""Drop a bullet the token limit cut off mid-line."""
	if "\n" in text:
		head, tail = text.rsplit("\n", 1)
		if tail and tail[-1] not in ".?!":
			kept = head.strip()
			if kept:
				return kept
	return _trim_to_sentence(text)


def _trim_to_sentence(text):
	last = max(text.rfind("."), text.rfind("?"), text.rfind("!"))
	if last >= 40:
		return text[:last + 1].strip()
	return text.strip()


def spread_blocked(model_spread, vegas_spread):
	"""True when either away-team spread is 15 points or wider.

	Exactly 15 is out. Under 15 is still eligible. None means that number
	is missing and does not by itself block the game.
	"""
	return _abs_spread_blocked(model_spread) or _abs_spread_blocked(vegas_spread)


def _abs_spread_blocked(spread):
	if spread is None:
		return False
	return abs(round(float(spread), 1)) >= MAX_ABS_SPREAD


def _drop_blocked_bullets(note, blocked):
	"""Remove published bullets for games at a 15-point spread or more.

	The prompt already omits those games. This is the backstop so a model
	bullet cannot put one on the page.
	"""
	if not note:
		return None
	if not blocked:
		return note
	kept = []
	removed = 0
	for line in note.replace("\r\n", "\n").split("\n"):
		item = _bullet_item(line.strip())
		if item is not None and _bullet_is_blocked(item, blocked):
			removed += 1
			continue
		kept.append(line)
	if removed:
		print("Daily wager note: removed {0} bullet(s) at a {1}-point spread".format(removed, MAX_ABS_SPREAD))
	text = "\n".join(kept).strip()
	return text or None


def _bullet_is_blocked(bullet, blocked):
	for away, home in blocked:
		if _name_in_text(away, bullet) or _name_in_text(home, bullet):
			return True
	return False


_TAKE_REC = re.compile(r" Take .+\.$")


def _rewrite_close_bullets(note, close):
	"""Force No side when the published bullet's gap is under 3 points.

	The prompt already says this. This is the backstop so a model bullet
	cannot turn a small gap into a side.
	"""
	if not note or not close:
		return note
	kept = []
	changed = 0
	for line in note.replace("\r\n", "\n").split("\n"):
		stripped = line.strip()
		item = _bullet_item(stripped)
		if item is not None and _bullet_matches_close(item, close) and not item.endswith("No side."):
			new_item = _TAKE_REC.sub(" No side.", item)
			if new_item != item:
				changed += 1
				indent = line[:len(line) - len(line.lstrip(" \t"))]
				kept.append(indent + stripped[:2] + new_item)
				continue
		kept.append(line)
	if changed:
		print("Daily wager note: set {0} bullet(s) under a {1}-point gap to No side.".format(changed, MIN_SIDE_GAP))
	text = "\n".join(kept).strip()
	return text or None


def _bullet_matches_close(bullet, close):
	for away, home in close:
		if _name_in_text(away, bullet) and _name_in_text(home, bullet):
			return True
	return False


def _name_in_text(name, text):
	"""True when name appears as its own team, not as a prefix of a longer one."""
	name = _strip_star(name).strip()
	if not name:
		return False
	start = 0
	while True:
		at = text.find(name, start)
		if at < 0:
			return False
		end = at + len(name)
		before_ok = at == 0 or not text[at - 1].isalnum()
		if before_ok and (end == len(text) or not text[end].isalnum()):
			rest = text[end:]
			# "Iowa" is not a hit inside "Iowa State".
			if rest.startswith(" ") and len(rest) > 1 and rest[1].isupper():
				start = at + 1
				continue
			return True
		start = at + 1


def side_call(model_spread, vegas_spread):
	"""Which side to take versus the market.

	Both numbers are the away team's spread. Negative means that team is favored.
	A model number more positive than Vegas fades the away team (call "home").
	A model number more negative than Vegas takes the away team (call "away").
	A gap under 3 points is not a side. Exactly 3 can still be called.
	"""
	if abs(float(model_spread) - float(vegas_spread)) < MIN_SIDE_GAP:
		return "none"
	if model_spread > vegas_spread + 1e-9:
		return "home"
	if vegas_spread > model_spread + 1e-9:
		return "away"
	return "none"


def describe_side(away, home, model_spread, vegas_spread):
	"""One bullet line: matchup, Vegas number, model number, rec.

	Numbers are the away team's spread. No sentence about who is favored.
	"""
	call = side_call(model_spread, vegas_spread)
	if call == "home":
		rec = "Take {0}.".format(home)
	elif call == "away":
		rec = "Take {0}.".format(away)
	else:
		rec = "No side."
	return "{away} vs {home}: Vegas {away} {vegas}, model {away} {model}. {rec}".format(
		away=away,
		home=home,
		vegas=_format_signed(vegas_spread),
		model=_format_signed(model_spread),
		rec=rec,
	)


def _rank_lookup(rankings_df):
	ranks = {}
	if rankings_df is None:
		return ranks
	try:
		names = list(rankings_df["Team"])
	except Exception:
		return ranks
	for index, name in enumerate(names):
		ranks[_strip_star(name)] = index + 1
	return ranks


def _top10_line(rankings_df):
	try:
		names = list(rankings_df["Team"])[:10]
	except Exception:
		return ""
	return ", ".join("{0}. {1}".format(index + 1, name) for index, name in enumerate(names))


def _strip_star(name):
	text = str(name).strip()
	if text.endswith("*"):
		return text[:-1]
	return text


def _number(value):
	if value is None:
		return None
	text = str(value).strip()
	if text.lower() in ("", "nl", "n/a", "nan", "none", "pk", "even", "—", "-"):
		return None
	try:
		return float(text)
	except ValueError:
		return None


def _format_number(value):
	if value is None:
		return ""
	if abs(value - round(value)) < 1e-9:
		return str(int(round(value)))
	return str(round(value, 1))


def _format_signed(value):
	"""Spread with a sign, matching a betting number: +2.2, -3.5, +6."""
	rounded = round(float(value), 1)
	if abs(rounded - round(rounded)) < 1e-9:
		return "{0:+d}".format(int(round(rounded)))
	return "{0:+.1f}".format(rounded)


def _site(value):
	if str(value).strip() in ("1", "1.0", "True", "true"):
		return "neutral"
	return "home"


def _games_table(predictions_df, ranks):
	"""Return prompt rows and matchups blocked for a 15-point spread.

	Blocked games are left out of the rows so the model is not given a bullet
	to copy. The caller also strips them from the published note.
	"""
	lines = []
	blocked = []
	close = []
	for _, row in predictions_df.iterrows():
		vegas = _number(row["Live Away Spread"])
		if vegas is None:
			continue
		away = str(row["Away"])
		home = str(row["Home"])
		model = _number(row["Away Pred. Spread"])
		if spread_blocked(model, vegas):
			blocked.append((away, home))
			continue
		gap = _number(row["Abs. Pred. Diff."])
		if gap is None and model is not None:
			gap = round(abs(vegas - model), 1)
		away_rank = ranks.get(_strip_star(away), "")
		home_rank = ranks.get(_strip_star(home), "")
		if model is None:
			reading = "Model spread is missing. Do not call a side."
		else:
			if abs(float(model) - float(vegas)) < MIN_SIDE_GAP:
				close.append((away, home))
			reading = describe_side(away, home, model, vegas)
		lines.append(
			"{away} | {away_rank} | {away_prob} | {home} | {home_rank} | {home_prob} | {site} | {model} | {vegas} | {gap} | {reading}".format(
				away=away,
				away_rank=away_rank,
				away_prob=row["Away Win Prob."],
				home=home,
				home_rank=home_rank,
				home_prob=row["Home Win Prob."],
				site=_site(row["Neutral"]),
				model=_format_number(model),
				vegas=_format_number(vegas),
				gap=_format_number(gap),
				reading=reading,
			)
		)
	return lines, blocked, close


def _prompt(date_str, top10, game_lines):
	header = (
		"Away | Away Elo rank | Away win% | Home | Home Elo rank | Home win% | "
		"Site | Model away spread | Vegas away spread | Gap | Bullet"
	)
	table = "\n".join([header] + game_lines)
	return (
		"You write a short note for a college basketball predictions page about which "
		"games are worth considering a wager on.\n\n"
		"Shape of the note: one or two sentences of prose, then a bulleted list someone "
		"can scan. Keep the prose. The list is the quick read. Do not dump every game. "
		"No headings, no preamble, and no disclaimer paragraph. If you have no bullet, "
		"the prose is one sentence and it must not name a matchup.\n\n"
		"Each bullet is one plain line and nothing more: matchup, Vegas spread, model "
		"spread, and the rec. Start the line with \"- \". No backticks. Do not write the "
		"column name Bullet. Do not echo the table. No sentences inside the bullet about "
		"who is favored. Do not explain the call. Use the numbers and the rec from that "
		"game's Bullet column. Do not flip the rec.\n\n"
		"Format samples only. Do not include these games unless they are in the table below:\n"
		"- Iowa State vs Tennessee: Vegas Iowa State -3.5, model Iowa State +2.2. Take Tennessee.\n"
		"- Michigan vs Miami: Vegas Michigan +2.5, model Michigan -6.2. Take Michigan.\n\n"
		"Sign rule. Negative spread means that team is favored. Both numbers in the table "
		"are the away team's spread, and the bullet writes that same number next to the "
		"away team's name. A model number more positive than the Vegas number means the "
		"model likes the away team less than the market (fade the away team / take the "
		"home team). A model number more negative than the Vegas number means the model "
		"likes the away team more than the market (take the away team / fade the home team).\n\n"
		"Exact example, which is only a sign lesson: {example} The bullet for that game is "
		"\"Iowa State vs Tennessee: Vegas Iowa State -3.5, model Iowa State +2.2. Take Tennessee.\" "
		"Do not say the model likes Iowa State. Do not say the model likes Iowa State "
		"to keep it close.\n\n"
		"Do not say \"keep it close\" unless the model spread is closer to zero than "
		"Vegas AND you name the side that implies. If the model and Vegas favor different "
		"teams, that is not \"keep it close.\" If you use that phrase, put it in the intro "
		"sentences, not in a bullet.\n\n"
		"Hard rule: do not highlight any game where the absolute Vegas spread is {cap} or more, "
		"or the absolute model predicted spread is {cap} or more. Both numbers are the away "
		"team's spread, same sign rules as above. A game at exactly {cap} is out. Under {cap} "
		"can still be called. Those games are already omitted from the table. Do not mention "
		"them in the prose or the bullets.\n\n"
		"A gap under 3 points is not a side. When the absolute difference between the model "
		"spread and the Vegas spread is under 3, the Bullet column says \"No side.\" Publish "
		"that rec. Do not turn it into a Take, including when both teams are in the Elo top 10. "
		"A gap of 3 or more can still be a side. Games at a {cap}-point spread stay out.\n\n"
		"Use your judgment about which other games are worth a look. These spots are not a "
		"hard filter that blocks every other game under the 15-point rule, but a game that "
		"meets one of them must be a bullet:\n"
		"- At least one of the two teams is in the Elo top 50, the absolute gap is 5 points "
		"or more, and the Vegas absolute spread is under 12.5.\n"
		"- The two teams are both in the Elo top 10, even when the gap is small. If that gap "
		"is under 3, the bullet still runs and the rec stays \"No side.\"\n"
		"If no game in the table meets either line, and you have no other game worth a bullet, "
		"write one sentence that says so. Do not name a matchup you are not bulleting.\n"
		"Games with no live Vegas spread are already omitted. Do not invent lines for them.\n"
		"A blank Elo rank means the team is outside the top 100.\n"
		"A trailing * on a team name means the team is new to the model and its rating is thin.\n\n"
		"Date: {date}\n"
		"Elo top 10: {top10}\n\n"
		"Games:\n"
		"{table}\n"
	).format(
		example=SIGN_EXAMPLE,
		cap=MAX_ABS_SPREAD,
		date=date_str or "today",
		top10=top10 or "unavailable",
		table=table,
	)
