# -*- coding: utf-8 -*-
from unittest.mock import MagicMock, patch

from api.services.crawler_manager import CrawlerManager
from tools import utils
from tools.httpx_util import make_async_client


def test_make_async_client_disables_trust_env_by_default():
    """make_async_client 默认禁用环境变量代理，防止误走终端 HTTP_PROXY"""
    with patch("tools.httpx_util.httpx.AsyncClient") as mock_client:
        make_async_client()
        assert mock_client.call_args.kwargs["trust_env"] is False

        make_async_client(proxy="http://1.2.3.4:8080")
        assert mock_client.call_args.kwargs["trust_env"] is False
        assert mock_client.call_args.kwargs["proxy"] == "http://1.2.3.4:8080"

        make_async_client(trust_env=True)
        assert mock_client.call_args.kwargs["trust_env"] is True


def test_crawler_subprocess_env_strips_proxy_vars():
    """CrawlerManager 子进程环境应剥离所有代理环境变量"""
    base_env = {
        "PATH": "/usr/bin",
        "HOME": "/Users/test",
        "HTTP_PROXY": "http://127.0.0.1:7897",
        "HTTPS_PROXY": "http://127.0.0.1:7897",
        "ALL_PROXY": "socks5://127.0.0.1:7897",
        "http_proxy": "http://127.0.0.1:7897",
        "https_proxy": "http://127.0.0.1:7897",
        "all_proxy": "socks5://127.0.0.1:7897",
    }
    env = CrawlerManager._build_subprocess_env(base_env=base_env, task_id=42)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        assert k not in env
    assert env["PATH"] == "/usr/bin"
    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["CRAWLER_TASK_ID"] == "42"


def test_extract_ip_from_response_variants():
    assert utils._extract_ip_from_response("Current IP Address: 183.62.123.188\n") == "183.62.123.188"
    assert utils._extract_ip_from_response("当前 IP：183.62.123.188  来自于：中国 广东 深圳  电信") == "183.62.123.188"
    assert utils._extract_ip_from_response("  116.228.10.1 \n") == "116.228.10.1"
    assert utils._extract_ip_from_response("<html>error</html>") == ""
    assert utils._extract_ip_from_response("999.999.1.1") == ""


def test_get_current_ip_prefers_domestic_and_bypasses_env_proxy():
    mock_resp = MagicMock()
    mock_resp.read.return_value = b"Current IP Address: 183.62.123.188\n"
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False

    mock_opener = MagicMock()
    mock_opener.open.return_value = mock_resp

    with patch("tools.utils.urllib.request.ProxyHandler") as mock_proxy_handler, \
         patch("tools.utils.urllib.request.build_opener", return_value=mock_opener):
        ip = utils.get_current_ip(force_refresh=True)
        assert ip == "183.62.123.188"
        mock_proxy_handler.assert_called_once_with({})
        called_req = mock_opener.open.call_args[0][0]
        assert called_req.full_url == "https://ddns.oray.com/checkip"
