# -*- coding: utf-8 -*-
"""Tests for fixed daily send-time dispatch mode (scheduled)."""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.services.monitor_service import (
    DEFAULT_EMAIL_SCHEDULE_TIMES,
    monitor_service,
    next_scheduled_datetime,
    normalize_dispatch_mode,
    normalize_schedule_times,
    seconds_until_next_schedule,
)


client = TestClient(app)


def _reset_monitor_state():
    monitor_service.is_running = False
    monitor_service.status = "stopped"
    monitor_service.is_crawling = False
    monitor_service.current_config = {}
    monitor_service.next_run_time = ""
    monitor_service.next_crawl_time = ""


def test_normalize_schedule_times_parses_multiple_formats_and_defaults():
    assert DEFAULT_EMAIL_SCHEDULE_TIMES == ["10:00", "14:00", "16:00"]
    assert normalize_schedule_times(None) == ["10:00", "14:00", "16:00"]
    assert normalize_schedule_times("") == ["10:00", "14:00", "16:00"]
    assert normalize_schedule_times("16:00, 10:00\n14:00") == ["10:00", "14:00", "16:00"]
    assert normalize_schedule_times(["16:00", "08:30", "16:00", "bad", "25:00"]) == ["08:30", "16:00"]
    assert normalize_schedule_times("9:5；14：30") == ["09:05", "14:30"]
    assert normalize_schedule_times("bad") == ["10:00", "14:00", "16:00"]
    assert normalize_dispatch_mode("scheduled") == "scheduled"
    assert normalize_dispatch_mode("count") == "count"
    assert normalize_dispatch_mode("weird") == "interval"


def test_next_scheduled_datetime_picks_next_slot_and_rolls_over_day():
    now = datetime(2026, 12, 22, 11, 30, 0)
    assert next_scheduled_datetime(["10:00", "14:00", "16:00"], now) == datetime(2026, 12, 22, 14, 0, 0)

    # exactly on a slot -> next slot, not the current instant
    assert next_scheduled_datetime(["10:00", "14:00", "16:00"], datetime(2026, 12, 22, 10, 0, 0)) == datetime(
        2026, 12, 22, 14, 0, 0
    )

    # after the last slot -> next day's first slot
    assert next_scheduled_datetime(["10:00", "14:00", "16:00"], datetime(2026, 12, 22, 17, 0, 0)) == datetime(
        2026, 12, 23, 10, 0, 0
    )

    # single custom slot later today
    now2 = datetime(2026, 12, 22, 8, 0, 0)
    assert next_scheduled_datetime(["08:30"], now2) == datetime(2026, 12, 22, 8, 30, 0)
    assert seconds_until_next_schedule(["08:30"], now2) == 1800.0


def test_api_monitor_start_accepts_scheduled_mode_and_ui_elements():
    res_html = client.get("/")
    assert res_html.status_code == 200
    html_txt = res_html.text
    for elem in (
        'id="monitor_email_mode_scheduled" name="email_dispatch_mode" value="scheduled"',
        'id="monitor-email-scheduled-panel"',
        'id="monitor-schedule-chips"',
        'id="monitor_schedule_time_picker"',
        'id="btn-add-schedule-time"',
        'id="btn-reset-schedule-times"',
        'id="monitor_email_schedule_times" name="email_schedule_times" value="10:00,14:00,16:00"',
    ):
        assert elem in html_txt

    res_js = client.get("/static/app.js")
    assert res_js.status_code == 200
    for key in (
        "email_schedule_times",
        "getMonitorScheduleTimes",
        "monitorEmailModeScheduledRadio",
        "DEFAULT_SCHEDULE_TIMES",
    ):
        assert key in res_js.text

    _reset_monitor_state()
    try:
        with patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock):
            res = client.post("/api/monitor/start", json={
                "keywords": "意外险,健康险",
                "email_dispatch_mode": "scheduled",
                "email_schedule_times": ["16:00", "08:30", "16:00", "bad"],
            })
            assert res.status_code == 200
            status = client.get("/api/monitor/status").json()
            cfg = status["config"]
            assert cfg["email_dispatch_mode"] == "scheduled"
            assert cfg["email_schedule_times"] == ["08:30", "16:00"]
            assert status["next_run_time"]

            # omit schedule times -> defaults 10:00 / 14:00 / 16:00
            client.post("/api/monitor/stop")
            res2 = client.post("/api/monitor/start", json={
                "keywords": "意外险",
                "email_dispatch_mode": "scheduled",
            })
            assert res2.status_code == 200
            cfg2 = client.get("/api/monitor/status").json()["config"]
            assert cfg2["email_schedule_times"] == ["10:00", "14:00", "16:00"]
    finally:
        client.post("/api/monitor/stop")
        _reset_monitor_state()


@pytest.mark.asyncio
async def test_scheduled_dispatch_loop_dispatches_without_starting_crawler():
    _reset_monitor_state()
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.current_config = {
        "email_dispatch_mode": "scheduled",
        "email_schedule_times": ["10:00", "14:00", "16:00"],
    }
    observed_calls = []

    async def fake_dispatch(start_next_crawler=True, triggered_by_completion=False):
        observed_calls.append((start_next_crawler, triggered_by_completion))
        monitor_service.is_running = False

    try:
        with patch("api.services.monitor_service.next_scheduled_datetime", return_value=datetime.now()), \
             patch.object(monitor_service, "_sleep_interruptible", new_callable=AsyncMock), \
             patch.object(monitor_service, "_update_task_db", new_callable=AsyncMock), \
             patch("api.services.monitor_service.asyncio.sleep", new_callable=AsyncMock), \
             patch.object(monitor_service, "_dispatch_tick", side_effect=fake_dispatch):
            await monitor_service._timer_dispatch_loop()
        assert observed_calls == [(False, False)]
        assert monitor_service.next_run_time
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.current_config = {}


@pytest.mark.asyncio
async def test_timer_loop_routes_scheduled_mode_to_scheduled_loop():
    _reset_monitor_state()
    monitor_service.current_config = {"email_dispatch_mode": "scheduled"}
    try:
        with patch.object(monitor_service, "_scheduled_dispatch_loop", new_callable=AsyncMock) as mock_sched:
            await monitor_service._timer_dispatch_loop(initial_delay_seconds=12.0)
        mock_sched.assert_awaited_once_with(initial_delay_seconds=12.0)
    finally:
        _reset_monitor_state()
