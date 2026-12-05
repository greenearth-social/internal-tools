import report

NAMES = report.METRICS
ENV = {"POSTHOG_PROJECT_ID": "42"}
ROWS = [
    ("11-02", dict.fromkeys(NAMES, 10) | {"Likes": 40, "Replies": 5, "Show more": 0}),
    ("11-09", dict.fromkeys(NAMES, 10) | {"Likes": 30, "Replies": 0, "Show more": 8}),
]
ROWS[0][1]["Show less"], ROWS[1][1]["Show less"] = 2, 3
NOTES = [report.NOTE, report.LAST_BAR.format("11-09"), report.CHG.format("11-02")]


def test_every_row_is_fetched_and_every_fetched_metric_is_a_row():
    assert sorted(NAMES) == sorted([*report.COUNTS, *report.QUERIES])


def test_change_is_signed_percent_and_dot_without_a_base():
    assert report.change(150, 100) == "+50%"
    assert report.change(30, 40) == "-25%"
    assert report.change(10, 10) == "+0%"
    assert report.change(1, 0) == "·"


def test_bars_scale_to_the_highest_value_and_stay_flat_when_all_are_zero():
    assert report.bars([0, 50, 100]) == "▁▅█"
    assert report.bars([7, 7]) == "██"
    assert report.bars([0, 0]) == "▁▁"


def test_table_has_a_header_then_one_line_per_metric_all_one_width():
    lines = report.table(ROWS)
    assert all(not x for x in lines[1::2])  # a blank line between rows
    lines = lines[::2]
    assert lines[0].split() == ["8", "Weeks", "11-09", "Chg"]
    assert [x.split()[:-3] for x in lines[1:]] == [n.split() for n in NAMES]
    assert lines[1 + NAMES.index("Likes")].split() == ["Likes", "█▇", "30", "-25%"]
    assert lines[1 + NAMES.index("Replies")].split() == ["Replies", "█▁", "0", "-100%"]
    assert lines[1 + NAMES.index("Show more")].split() == ["Show", "more", "▁█", "8", "·"]
    assert lines[1 + NAMES.index("Show less")].split() == ["Show", "less", "▆█", "3", "+50%"]
    assert len({len(x) for x in lines}) == 1


def test_table_of_a_single_week_has_no_change_to_show():
    assert [x.split()[-1] for x in report.table(ROWS[:1])[2::2]] == ["·"] * len(NAMES)


def test_count_is_exact_under_10_000_and_three_digits_with_a_unit_from_there():
    shown = {0: "0", 9_999: "9,999", 10_000: "10.0k", 25_346: "25.3k", 99_949: "99.9k"}
    shown |= {99_950: "100k", 298_287: "298k", 999_499: "999k", 999_500: "1.00M"}
    shown |= {1_294_000: "1.29M", 12_940_000: "12.9M", 129_400_000: "129M"}
    assert {n: report.count(n) for n in shown} == shown


def test_table_fits_a_phone_screen_at_its_widest_count_and_change():
    rows = [(week, dict.fromkeys(NAMES, 25_346)) for week, _ in ROWS]
    rows[1][1]["Likes"] = 0  # -100%, the widest change
    assert max(len(x) for x in report.table(rows)) <= 34


def test_report_is_the_title_the_table_and_the_notes():
    lines = report.report(ROWS).splitlines()
    assert lines[0] == report.TITLE
    assert lines[2:-4] == report.table(ROWS)
    assert lines[-3:] == NOTES


def test_message_has_only_the_table_in_the_code_block_and_colour_adds_only_escapes():
    head, block, tail = report.message(ROWS, ENV).split("```")
    assert head == f"**{report.TITLE}**\n"
    assert report.ESCAPE.sub("", block) == "ansi\n" + "\n".join(report.table(ROWS)) + "\n"
    assert tail.splitlines()[1:-1] == NOTES


def test_notes_of_a_single_week_say_nothing_about_chg():
    assert report.notes(ROWS[:1]) == [report.NOTE, report.LAST_BAR.format("11-02")]


def test_change_is_green_when_good_yellow_when_bad_and_plain_when_small():
    assert report.verdict(150, 100, True) == report.GREEN
    assert report.verdict(30, 40, True) == report.YELLOW
    assert report.verdict(3, 2, False) == report.YELLOW
    assert report.verdict(2, 3, False) == report.GREEN
    assert report.verdict(10, 10, True) is None
    assert report.verdict(109, 100, True) is None
    assert report.verdict(91, 100, True) is None
    assert report.verdict(90, 100, True) == report.YELLOW
    assert report.verdict(8, 0, True) is None
    lines = report.table(ROWS, color=True)[::2]
    assert "\x1b[33m" in lines[8] and "\x1b[32m" not in lines[8]  # likes fell
    assert "\x1b[33m" in lines[12] and "\x1b[32m" not in lines[12]  # show less rose


def test_a_report_of_large_weeks_fits_in_one_discord_message():
    rows = [(f"01-{d:02}", dict.fromkeys(NAMES, 9_999_999)) for d in range(1, report.WEEKS + 1)]
    assert len(report.message(rows, ENV)) <= report.DISCORD_LIMIT


def test_the_message_ends_with_links_to_the_readme_and_the_posthog_dashboard():
    assert report.message(ROWS, ENV).endswith(
        f"[Row definitions (README)](<{report.README}>) · "
        f"[More detail (PostHog)](<https://us.posthog.com/project/42/dashboard/{report.DASHBOARD}>)"
    )


def test_weeks_merges_the_replies_of_every_query(monkeypatch):
    sent = []

    def fake_post_json(url, payload, token=None):
        sql = payload["query"]["query"]
        assert payload["query"]["filters"] == {"filterTestAccounts": True}
        assert sql.count(report.TEAM_OUT) == 1
        sent.append((url, token, sql))
        if sql in report.QUERIES.values():  # one value per week, the second week missing
            return {"results": [["2026-11-02", 7.0]]}
        counts = range(len(report.COUNTS))
        return {"results": [["2026-11-02T00:00:00Z", *counts], ["2026-11-09", *counts]]}

    monkeypatch.setattr(report, "post_json", fake_post_json)
    rows = report.weeks({"POSTHOG_PROJECT_ID": "42", "POSTHOG_API_KEY": "key"})
    assert [week for week, _ in rows] == ["11-02", "11-09"]
    assert all(sorted(values) == sorted(NAMES) for _, values in rows)
    assert rows[0][1]["Likes"] == list(report.COUNTS).index("Likes")
    assert [values["New users"] for _, values in rows] == [7, 0]
    assert {(url, token) for url, token, _ in sent} == {
        ("https://us.posthog.com/api/projects/42/query/", "key")
    }
    assert len(sent) == 1 + len(report.QUERIES)
