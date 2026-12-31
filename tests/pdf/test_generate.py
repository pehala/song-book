"""Tests for PDF generation and scheduling."""

import logging
from unittest.mock import Mock

import pytest
from django.conf import settings
from django.core.cache import cache
from django.urls import reverse
from django.utils.timezone import now
from weasyprint.logger import PROGRESS_LOGGER

from backend.utils import regenerate_pdf
from pdf.generate import (
    ProgressFilter,
    Timer,
    generate_file_now,
    generate_pdf,
    generate_pdf_file,
    generate_pdf_job,
    get_base_url,
    layout_progress,
)
from pdf.models import Status
from pdf.models.request import PDFFile
from tenants.utils import tenant_cache_key

pytestmark = pytest.mark.django_db


@pytest.fixture
def printable(category, song, archived_song):
    """A category that is ready to be printed."""
    category.title = "Campfire Songbook"
    category.save()
    return category


def test_scheduling_creates_a_file_for_the_template(category, mock_weasyprint):
    """The file records which tenant and template it came from, and is scheduled for now."""
    before = now()
    file = generate_pdf_file(category)

    assert PDFFile.objects.get(template=category) == file
    assert file.tenant == category.tenant
    assert file.filename == category.filename
    assert before <= file.scheduled_at <= now()


def test_a_delayed_request_waits_to_be_rendered(category):
    """A file queued for later is left alone until its time comes."""
    file = generate_pdf_file(category, delay=600)

    file.refresh_from_db()
    assert file.status == Status.SCHEDULED


def test_scheduling_honours_the_delay(category):
    """A delayed request is scheduled into the future."""
    file = generate_pdf_file(category, delay=600)

    assert (file.scheduled_at - now()).total_seconds() > 300


def test_scheduling_takes_the_display_name_of_the_template(category, mock_weasyprint):
    """The file is named publicly as the template is."""
    category.display_name = "Campfire"
    category.save()

    file = generate_pdf_file(category)

    assert (file.display_name, file.name) == ("Campfire", "Campfire")


def test_song_edit_regenerates_the_all_songs_file_with_the_display_name(mock_weasyprint, song, all_songs_template):
    """The automatically regenerated all songs file keeps the public name set on the template."""
    all_songs_template.display_name = "Everything"
    all_songs_template.save()

    regenerate_pdf(song)

    assert PDFFile.objects.get(template=all_songs_template).display_name == "Everything"


def test_scheduling_copies_visibility(make_category, tenant):
    """A private template produces a private file."""
    category = make_category(tenant, name="Private", slug="private", public=False)

    assert generate_pdf_file(category).public is False


def test_the_background_task_renders_the_pdf(printable, mock_weasyprint):
    """Running the queued job produces the file the worker was asked for."""
    file = generate_pdf_file(printable, delay=600)

    generate_pdf_job.call_local(file, printable)

    file.refresh_from_db()
    assert file.status == Status.DONE
    assert file.file.read().startswith(b"%PDF")


def test_generating_stores_the_file_and_how_long_it_took(printable, pdf_file, mock_weasyprint):
    """The rendered file, the elapsed time and the time it was done, which orders the files, are stored."""
    before = now()

    generate_pdf(pdf_file, printable)

    pdf_file.refresh_from_db()
    assert pdf_file.file.name.endswith(".pdf")
    assert pdf_file.time_elapsed >= 0
    assert pdf_file.update_date >= before


def test_generating_drops_the_files_menu_cache(printable, pdf_file, tenant, mock_weasyprint):
    """A finished PDF has to appear in the navigation."""
    key = tenant_cache_key(tenant, settings.PDF_CACHE_KEY)
    cache.set(key, ["stale"], 60)

    generate_pdf(pdf_file, printable)

    assert cache.get(key) is None


def test_generating_a_manual_template(manual_template, pdf_song_entry, mock_weasyprint):
    """Templates whose songs were picked by hand are rendered as well."""
    file = generate_pdf_file(manual_template)

    success, _ = generate_pdf(file, manual_template)

    file.refresh_from_db()
    assert success
    assert file.status == Status.DONE


def test_failed_generation_is_recorded(printable, monkeypatch):
    """A rendering error leaves the file marked as failed."""

    def explode(*args, **kwargs):
        raise RuntimeError("rendering is broken")

    monkeypatch.setattr("pdf.generate.render_to_string", explode)
    file = generate_pdf_file(printable)

    success, _ = generate_pdf(file, printable)

    file.refresh_from_db()
    assert not success
    assert file.status == Status.FAILED


def test_base_url_comes_from_the_settings(settings):
    """A configured base url is used to resolve static files."""
    settings.WEASYPRINT_BASEURL = "/custom/"

    assert get_base_url() == "/custom/"


def test_base_url_falls_back_to_the_index(settings):
    """Without configuration the site root is used."""
    del settings.WEASYPRINT_BASEURL

    assert get_base_url() == "/"


def test_timer_measures_the_block():
    """The timer reports a non negative duration."""
    timer = Timer()

    with timer:
        pass

    assert timer.duration >= 0


def record(message):
    """Returns a log record with the given message."""
    return logging.LogRecord("test", logging.INFO, __file__, 1, message, None, None)


def test_progress_filter_stores_the_step(make_pdf_file):
    """Weasyprint progress messages are mirrored onto the file."""
    file = make_pdf_file()

    assert ProgressFilter(file).filter(record("Step 4 - Creating formatting structure"))

    file.refresh_from_db()
    assert file.progress == 4


def test_progress_filter_skips_repeated_steps(make_pdf_file, django_assert_num_queries):
    """The same step is not written to the database twice."""
    file = make_pdf_file()
    log_filter = ProgressFilter(file)
    log_filter.filter(record("Step 2 - Fetching and parsing CSS"))

    with django_assert_num_queries(0):
        log_filter.filter(record("Step 2 - Fetching and parsing CSS"))

    file.refresh_from_db()
    assert file.progress == 2


def test_layout_page_follows_the_render(anon_client, make_pdf_file, monkeypatch, django_assert_num_queries):
    """The current page is sampled per file without a database write for each page."""
    file = make_pdf_file(status=Status.IN_PROGRESS)
    other = make_pdf_file(status=Status.IN_PROGRESS, progress=5)
    url = reverse("pdf:files:info", kwargs={"pk": file.pk})
    clock = Mock(return_value=0)
    monkeypatch.setattr("pdf.generate.monotonic", clock)

    with ProgressFilter(file):
        PROGRESS_LOGGER.info("Step 5 - Creating layout - Page %d", 1)
        assert anon_client.get(url).json()["layout"] == {"page": 1, "repaginating": False}
        assert layout_progress(other.tenant, other) is None
        with django_assert_num_queries(0):
            PROGRESS_LOGGER.info("Step 5 - Creating layout - Page 2")
            assert layout_progress(file.tenant, file)["page"] == 1
            clock.return_value = 1
            PROGRESS_LOGGER.info("Step 5 - Creating layout - Page 20 (up-to-date)")
        data = anon_client.get(url).json()
        assert data["layout"] == {"page": 20, "repaginating": False}
        assert data["progress"] == 5
        PROGRESS_LOGGER.info("Step 5 - Creating layout - Page 1")
        clock.return_value = 2
        PROGRESS_LOGGER.info("Step 5 - Creating layout - Page 2")
        assert anon_client.get(url).json()["layout"] == {"page": 2, "repaginating": True}
        PROGRESS_LOGGER.info("Step 6 - Creating PDF")
        assert anon_client.get(url).json()["layout"] is None


def test_progress_ignores_unrelated_messages_and_other_threads(pdf_file):
    """Only the rendering thread's own progress changes the file."""
    other = record("Step 5 - Creating layout - Page 2")
    other.thread = -1
    progress = ProgressFilter(pdf_file)
    assert progress.filter(other)
    assert progress.filter(record("Unknown message"))
    assert pdf_file.progress == 0


def test_progress_falls_back_to_steps_without_a_cache(pdf_file, printable, monkeypatch, mock_weasyprint):
    """A missing shared cache cannot prevent layout or reporting its step."""
    unavailable = Mock()
    unavailable.set.side_effect = unavailable.get.side_effect = unavailable.delete.side_effect = ConnectionError()
    monkeypatch.setattr("pdf.generate.cache", unavailable)
    write_pdf = mock_weasyprint.return_value.write_pdf.side_effect

    def render(*args, **kwargs):
        PROGRESS_LOGGER.info("Step 5 - Creating layout - Page 2")
        assert pdf_file.progress == 5
        assert layout_progress(pdf_file.tenant, pdf_file) is None
        write_pdf(*args, **kwargs)

    mock_weasyprint.return_value.write_pdf.side_effect = render
    success, _ = generate_pdf(pdf_file, printable)
    assert success
    assert pdf_file.status == Status.DONE


def test_failed_render_stops_tracking_pages(printable, pdf_file, mock_weasyprint):
    """A failing renderer leaves no logger filter attached to the failed file."""
    filters = PROGRESS_LOGGER.filters.copy()
    mock_weasyprint.return_value.write_pdf.side_effect = RuntimeError("rendering failed")

    success, _ = generate_pdf(pdf_file, printable)

    assert not success
    assert PROGRESS_LOGGER.filters == filters


def test_generating_now_runs_a_scheduled_file(category, mock_weasyprint):
    """A file waiting for its time is generated at once."""
    file = generate_pdf_file(category, delay=600)

    assert generate_file_now(file)

    file.refresh_from_db()
    assert file.status == Status.DONE
    assert (now() - file.scheduled_at).total_seconds() < 60


@pytest.mark.parametrize("status", [Status.IN_PROGRESS, Status.DONE, Status.FAILED])
def test_a_file_that_is_not_scheduled_is_not_generated_now(category, mock_weasyprint, status):
    """Only a scheduled file can be generated now."""
    file = generate_pdf_file(category, delay=600)
    PDFFile.objects.filter(pk=file.pk).update(status=status)
    file.refresh_from_db()

    assert not generate_file_now(file)

    mock_weasyprint.assert_not_called()
    file.refresh_from_db()
    assert file.status == status


def test_a_file_without_a_template_is_not_generated_now(category, mock_weasyprint):
    """A file whose template was deleted cannot be generated."""
    file = generate_pdf_file(category, delay=600)
    PDFFile.objects.filter(pk=file.pk).update(template=None)
    file.refresh_from_db()

    assert not generate_file_now(file)

    mock_weasyprint.assert_not_called()


def test_the_original_job_leaves_a_file_that_was_generated_now(category, mock_weasyprint):
    """The job still due at the original time does not generate the file a second time."""
    file = generate_pdf_file(category, delay=600)
    generate_file_now(file)

    generate_pdf_job.call_local(file, category)

    assert mock_weasyprint.call_count == 1


def test_a_job_leaves_a_deleted_file(category, mock_weasyprint):
    """A file deleted while it waited is neither generated nor brought back."""
    file = generate_pdf_file(category, delay=600)
    file.delete()

    generate_pdf_job.call_local(file, category)

    mock_weasyprint.assert_not_called()
    assert not PDFFile.objects.filter(pk=file.pk).exists()
