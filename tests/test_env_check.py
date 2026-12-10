# -*- coding: utf-8 -*-
import pytest
from unittest.mock import patch, AsyncMock
from fastapi.testclient import TestClient

from api.main import app
from api.services.env_check_service import EnvCheckService
from media_platform.xhs.exception import RiskControlError


client = TestClient(app)


@pytest.mark.asyncio
async def test_env_check_network_overseas_and_dual_stack():
    """测试场景：检测到海外出口 IP 与 IPv4/IPv6 双栈分流时准确给出风控警告"""
    svc = EnvCheckService()

    with patch("api.services.env_check_service._detect_proxy_settings", return_value={
        "env_proxies": {},
        "system_proxies": {"HTTP": "127.0.0.1:7890"},
        "has_proxy": True,
    }), patch("api.services.env_check_service._query_outbound_ip_info", new_callable=AsyncMock) as mock_ip:
        mock_ip.return_value = {
            "ipv4": "194.50.154.71",
            "ipv6": "2a12:a305:4::40ae",
            "geo": {"countryCode": "NL", "country": "荷兰", "regionName": "北荷兰", "city": "阿姆斯特丹", "isp": "TestISP"},
        }
        res = await svc.check_network()
        assert res["status"] == "error"
        assert "194.50.154.71" in res["summary"]
        assert "荷兰" in res["summary"]
        assert "127.0.0.1:7890" in res["detail"]


@pytest.mark.asyncio
async def test_env_check_network_cn_direct_ok():
    """测试场景：中国内地纯直连单栈 IP 时判定为健康"""
    svc = EnvCheckService()

    with patch("api.services.env_check_service._detect_proxy_settings", return_value={
        "env_proxies": {},
        "system_proxies": {},
        "has_proxy": False,
    }), patch("api.services.env_check_service._query_outbound_ip_info", new_callable=AsyncMock) as mock_ip:
        mock_ip.return_value = {
            "ipv4": "116.228.10.1",
            "ipv6": None,
            "geo": {"countryCode": "CN", "country": "中国", "regionName": "上海", "city": "上海", "isp": "China Telecom"},
        }
        res = await svc.check_network()
        assert res["status"] == "ok"
        assert "中国" in res["summary"]


@pytest.mark.asyncio
async def test_env_check_xhs_feed_461_verifytype_124():
    """测试场景：selfinfo 和 search 通过，但 /v1/feed 命中 Verifytype=124 时准确报错"""
    svc = EnvCheckService()
    cdp_meta = {
        "connected": True,
        "has_web_session": True,
        "chrome_ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/158.0.0.0 Safari/537.36",
        "cookie_str": "web_session=0400abcd; a1=1a21xyz",
        "cookie_dict": {"web_session": "0400abcd", "a1": "1a21xyz"},
    }

    with patch("api.services.env_check_service.XiaoHongShuClient") as MockClient:
        instance = MockClient.return_value
        instance.query_self = AsyncMock(return_value={"code": 0, "data": {"result": {"success": True}}})
        instance.get_note_by_keyword = AsyncMock(return_value={
            "items": [{"id": "note123", "xsec_source": "pc_search", "xsec_token": "tok"}]
        })
        instance.get_note_by_id = AsyncMock(
            side_effect=RiskControlError("HTTP 461", status_code=461, verify_type="124")
        )

        res = await svc.check_xhs_account_and_risk(cdp_meta, probe_detail=True, keywords="猫咪", search_sort_type="latest")
        assert res["status"] == "error"
        assert "Verifytype=124" in res["summary"]
        assert res["meta"]["feed_ok"] is False
        # 验证真实模拟了 page_size=20 且使用 latest 排序
        kw_call = instance.get_note_by_keyword.call_args[1]
        assert kw_call["page_size"] == 20
        assert kw_call["keyword"] == "猫咪"
        assert kw_call["sort"].value == "time_descending"


@pytest.mark.asyncio
async def test_env_check_empty_search_warns_instead_of_false_ok():
    """测试场景：搜索返回 0 条结果时绝不假装通过，应给出 warn 提醒未能实测详情接口"""
    svc = EnvCheckService()
    cdp_meta = {
        "connected": True,
        "has_web_session": True,
        "chrome_ua": "Mozilla/5.0 Chrome/158.0.0.0",
        "cookie_str": "web_session=0400abcd; a1=1a21xyz",
        "cookie_dict": {"web_session": "0400abcd", "a1": "1a21xyz"},
    }

    with patch("api.services.env_check_service.XiaoHongShuClient") as MockClient:
        instance = MockClient.return_value
        instance.query_self = AsyncMock(return_value={"code": 0, "data": {"result": {"success": True}}})
        instance.get_note_by_keyword = AsyncMock(return_value={"has_more": False, "items": []})

        res = await svc.check_xhs_account_and_risk(cdp_meta, probe_detail=True, keywords="猫咪")
        assert res["status"] == "warn"
        assert res["meta"]["feed_ok"] is False


@pytest.mark.asyncio
async def test_env_check_network_split_routing_ok():
    """测试场景：Clash 规则分流模式下国内域名走中国内地 IP、海外走代理且无 IPv6 时判定正常"""
    svc = EnvCheckService()

    with patch("api.services.env_check_service._detect_proxy_settings", return_value={
        "env_proxies": {},
        "system_proxies": {},
        "has_proxy": False,
    }), patch("api.services.env_check_service._query_outbound_ip_info", new_callable=AsyncMock) as mock_ip:
        mock_ip.return_value = {
            "ipv4": "194.50.154.71",
            "cn_ipv4": "183.62.123.188",
            "ipv6": None,
            "geo": {"countryCode": "JP", "country": "日本", "city": "Tokyo"},
            "cn_geo": {"countryCode": "CN", "country": "中国", "regionName": "广东", "city": "深圳", "isp": "Chinanet"},
        }
        res = await svc.check_network()
        assert res["status"] == "ok"
        assert "183.62.123.188" in res["summary"]
        assert "分流模式" in res["advice"]


@pytest.mark.asyncio
async def test_env_check_infra_detects_smtp_550_auth_failure():
    """测试场景：SMTP 465 TCP 可达但 550 登录认证失败时，体检必须标红报错而非误报正常"""
    svc = EnvCheckService()

    with patch("socket.create_connection"), \
         patch("api.services.env_check_service.EmailSender.verify_auth", return_value={
             "success": False,
             "code": 550,
             "msg": "邮箱身份验证失败(代码 550 (用户无权登录))",
         }):
        res = await svc.check_infra(sender_email="pagetmore@126.com", auth_code="GQZhDcvnAWhE7mAz")
        assert res["status"] == "error"
        assert "认证失败" in res["summary"]
        assert "550" in res["detail"]
        assert res["meta"]["smtp_ok"] is False


def test_api_monitor_check_env_sanitizes_cookies():
    """测试场景：/api/monitor/check_env 接口汇总状态且不向前端泄露完整 Cookie 原文"""
    with patch("api.services.env_check_service.env_check_service.check_network", new_callable=AsyncMock) as m_net, \
         patch("api.services.env_check_service.env_check_service.check_cdp_and_cookies", new_callable=AsyncMock) as m_cdp, \
         patch("api.services.env_check_service.env_check_service.check_xhs_account_and_risk", new_callable=AsyncMock) as m_xhs, \
         patch("api.services.env_check_service.env_check_service.check_infra", new_callable=AsyncMock) as m_inf:

        m_net.return_value = {"key": "network", "title": "网络", "status": "ok", "summary": "ok", "detail": "", "advice": "", "meta": {}}
        m_cdp.return_value = {
            "key": "cdp",
            "title": "CDP",
            "status": "ok",
            "summary": "ok",
            "detail": "Cookie 摘要",
            "advice": "",
            "meta": {"connected": True, "cookie_str": "SECRET_RAW_COOKIE", "cookie_dict": {"web_session": "SECRET"}},
        }
        m_xhs.return_value = {"key": "xhs_api", "title": "XHS", "status": "ok", "summary": "ok", "detail": "", "advice": "", "meta": {}}
        m_inf.return_value = {"key": "infra", "title": "基础设施", "status": "ok", "summary": "ok", "detail": "", "advice": "", "meta": {}}

        resp = client.post("/api/monitor/check_env", json={"probe_detail": True})
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["overall"] == "ok"
        assert "SECRET_RAW_COOKIE" not in resp.text
        cdp_item = [c for c in data["checks"] if c["key"] == "cdp"][0]
        assert "cookie_str" not in cdp_item["meta"]
        assert "cookie_dict" not in cdp_item["meta"]
        assert "browser_b1" not in cdp_item["meta"]


@pytest.mark.asyncio
async def test_env_check_blocks_polluted_xsecappid_context():
    """测试场景：xsecappid 被覆写为 fe-login 时，探活自检直接拦截报错，不放行污染上下文"""
    svc = EnvCheckService()
    cdp_meta = {
        "connected": True,
        "has_web_session": True,
        "chrome_ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/158.0.0.0 Safari/537.36",
        "cookie_str": "web_session=0400abcd; a1=1a21xyz; xsecappid=fe-login",
        "cookie_dict": {"web_session": "0400abcd", "a1": "1a21xyz", "xsecappid": "fe-login"},
    }

    res = await svc.check_xhs_account_and_risk(cdp_meta, probe_detail=True, keywords="猫咪")
    assert res["status"] == "error"
    assert "fe-login" in res["summary"]
    assert res["meta"]["cookie_context_ok"] is False
