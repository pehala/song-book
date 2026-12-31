"""Browser tests of the server pages whose content is drawn by the client."""

import json

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from analytics.models import DayStatistic

pytestmark = pytest.mark.usefixtures("offline_cdn")


@pytest.fixture
def render_info(page):
    """Answers the progress page's polling with the given states, the last one for good."""
    states = []

    def answer(route):
        state = states.pop(0) if len(states) > 1 else states[0]
        route.fulfill(body=json.dumps(state), content_type="application/json")

    page.route("**/pdf/files/info/*", answer)
    return states


def info(progress=0, ready=False, failed=False, link=None):
    """Returns the answer of the render progress endpoint for the given state."""
    return {"ready": ready, "failed": failed, "progress": progress, "link": link, "scheduled_at": None}


def test_progress_follows_the_render(page, library, pdf_file, render_info):
    """The steps of the render are shown until the finished file can be downloaded."""
    render_info.extend([info(), info(progress=2), info(progress=7, ready=True, link="/media/songbook.pdf")])

    page.goto(reverse("pdf:files:wait", kwargs={"pk": pdf_file.pk}))

    expect(page.get_by_text("songbook.pdf", exact=True)).to_be_visible()
    expect(page.get_by_role("status").filter(has_text="Completed")).to_be_visible()
    expect(page.get_by_role("link", name="/media/songbook.pdf")).to_have_attribute("href", "/media/songbook.pdf")
    expect(page.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "100")


def test_progress_reports_a_failed_render(page, library, pdf_file, render_info):
    """A render that failed is not polled for ever."""
    render_info.append(info(progress=3, failed=True))

    page.goto(reverse("pdf:files:wait", kwargs={"pk": pdf_file.pk}))

    expect(page.get_by_role("status").filter(has_text="Failed")).to_be_visible()
    expect(page.get_by_role("link", name="Back to all files")).to_be_visible()


@pytest.mark.usefixtures("library")
@pytest.mark.parametrize(
    "messages",
    [
        ("en", "Generating layout", "Laying out page 20", "Updating layout on page 2", "Creating PDF"),
        ("cs", "Generování rozložení", "Sazba stránky 20", "Aktualizace sazby stránky 2", "Vytváření PDF"),
    ],
)
def test_progress_shows_the_current_page_during_layout(page, live_server, pdf_file, render_info, messages):
    """The page changes while the progress bar stays on the fifth of seven steps."""
    language, layout, first_pass, second_pass, creating = messages
    page.context.add_cookies([{"name": "django_language", "value": language, "url": live_server.url}])
    state = info(progress=5)
    render_info.append(state)

    page.goto(reverse("pdf:files:wait", kwargs={"pk": pdf_file.pk}))

    expect(page.get_by_role("status").filter(has_text=layout)).to_be_visible()
    state["layout"] = {"page": 20, "repaginating": False}
    expect(page.get_by_role("status").filter(has_text=first_pass)).to_be_visible()
    expect(page.get_by_role("progressbar")).to_have_text("5/7")
    state["layout"] = {"page": 2, "repaginating": True}
    expect(page.get_by_role("status").filter(has_text=second_pass)).to_be_visible()
    state.update(info(progress=6))
    expect(page.get_by_role("status").filter(has_text=creating)).to_be_visible()


def test_progress_is_polled_from_the_server(page, library, pdf_file):
    """Without stubs the page shows what the server reports about a queued file."""
    page.goto(reverse("pdf:files:wait", kwargs={"pk": pdf_file.pk}))

    expect(page.get_by_role("status").filter(has_text="Waiting for start")).to_be_visible()
    expect(page.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "0")


# Stands in for Chart.js: keeps what the page draws in window.chart
FAKE_CHART = """
window.Chart = class {
    constructor(canvas, config) {
        Object.assign(this, config);
        window.chart = this;
    }
    update() {}
    destroy() {}
};
"""


@pytest.fixture
def chart(page):
    """Replaces the Chart.js library from the CDN with a stub that records what is drawn."""
    page.route(
        "https://cdn.jsdelivr.net/npm/chart.js@*/**",
        lambda route: route.fulfill(body=FAKE_CHART, content_type="application/javascript"),
    )


@pytest.fixture
def statistics(library):
    """Today's hits of the library: five on its category, three on all songs."""
    DayStatistic.objects.create(tenant=library, key="cs", hits=5)
    DayStatistic.objects.create(tenant=library, key="all", hits=3)


def drawn(page):
    """Returns the labels and the hits the stub chart was given."""
    return page.evaluate("({labels: window.chart?.data.labels, hits: window.chart?.data.datasets[0].data})")


@pytest.mark.usefixtures("statistics")
def test_analytics_draws_the_hits(page, staff_user, sign_in, chart, poll):
    """The chart shows a week of hits of every page, today last."""
    sign_in(staff_user)
    page.goto(reverse("analytics:index"))

    expect(page.get_by_label("Keys").locator("option")).to_have_text(["All", "All songs", "Česky"])
    poll(lambda: page.evaluate("window.chart !== undefined"))
    assert len(drawn(page)["labels"]) == 7
    assert drawn(page)["hits"][-1] == 8


@pytest.mark.usefixtures("statistics")
def test_analytics_follows_the_choices(page, staff_user, sign_in, chart, poll):
    """Picking a key and a range redraws the chart with their hits."""
    sign_in(staff_user)
    page.goto(reverse("analytics:index"))
    expect(page.get_by_label("Keys").locator("option")).to_have_count(3)

    page.get_by_label("Keys").select_option(label="Česky")
    poll(lambda: page.evaluate("window.chart?.data.datasets[0].data.at(-1) === 5"))
    page.get_by_label("Date range").select_option(label="Month")
    poll(lambda: page.evaluate("window.chart?.data.labels.length === 30"))

    assert drawn(page)["hits"][-1] == 5


def test_analytics_without_chart_library(page, statistics, staff_user, sign_in):
    """Without the CDN the page says why there is no chart."""
    sign_in(staff_user)
    page.goto(reverse("analytics:index"))

    expect(page.get_by_role("alert")).to_have_text("The chart could not be loaded")
