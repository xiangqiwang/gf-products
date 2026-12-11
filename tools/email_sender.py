# -*- coding: utf-8 -*-
"""
MediaCrawler 邮件发送核心工具模块 (Email Sender)
支持服务商：QQ邮箱、163网易邮箱、126网易邮箱、Gmail、自定义企业邮箱等
特性：
1. 智能匹配主流邮箱 SMTP 服务器、端口与加密模式 (SSL/TLS)
2. 支持富文本 HTML 邮件模板渲染（适用于爬虫任务完成报告、统计指标）
3. 支持带附件发送（Excel、CSV、ZIP、截图等，自动处理中文文件名防止乱码）
4. 规范邮件 RFC 标头，避免被网易/QQ判定为垃圾邮件 (SPAM)
"""

import html
import os
import re
import smtplib
import threading
import time
from dataclasses import dataclass
from email.header import Header
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid
from typing import Any, Dict, List, Optional, Tuple, Type, Union

DEFAULT_BRAND_NAME = "XQEyes UGC商机嗅探"

# 主流服务商 SMTP 默认配置字典
SMTP_CONFIG_MAP = {
    "qq.com": {
        "name": "QQ 邮箱",
        "host": "smtp.qq.com",
        "port": 465,
        "use_ssl": True,
        "notes": "需在 QQ邮箱 设置 -> 账户 开启 POP3/SMTP 服务，使用生成的 16 位授权码作为密码"
    },
    "163.com": {
        "name": "163 网易邮箱",
        "host": "smtp.163.com",
        "port": 465,
        "use_ssl": True,
        "notes": "需在 163邮箱 设置 -> POP3/SMTP/IMAP 开启服务并新增授权密码"
    },
    "126.com": {
        "name": "126 网易邮箱",
        "host": "smtp.126.com",
        "port": 465,
        "use_ssl": True,
        "notes": "需在 126邮箱 设置 -> POP3/SMTP/IMAP 开启服务并新增授权密码"
    },
    "gmail.com": {
        "name": "Google Gmail",
        "host": "smtp.gmail.com",
        "port": 587,
        "use_ssl": False,  # 587 使用 STARTTLS
        "notes": "需在 Google 账户 开启两步验证，并在安全性中生成 16 位『应用专用密码 (App Password)』；国内网络需具备代理环境"
    },
    "outlook.com": {
        "name": "Microsoft Outlook",
        "host": "smtp.office365.com",
        "port": 587,
        "use_ssl": False,
        "notes": "使用微软应用密码或启用 SMTP AUTH"
    },
    "aliyun.com": {
        "name": "阿里邮箱",
        "host": "smtp.aliyun.com",
        "port": 465,
        "use_ssl": True,
        "notes": "开启客户端 SMTP 服务并使用授权码"
    }
}


def get_smtp_preset(email_addr: str) -> Optional[Dict]:
    """根据邮箱地址后缀自动匹配预设的 SMTP 配置"""
    if not email_addr or "@" not in email_addr:
        return None
    domain = email_addr.split("@")[-1].strip().lower()
    return SMTP_CONFIG_MAP.get(domain)


class EmailSender:
    def __init__(
        self,
        sender_email: str,
        auth_code: str,
        smtp_host: Optional[str] = None,
        smtp_port: Optional[int] = None,
        use_ssl: Optional[bool] = None,
        sender_name: str = DEFAULT_BRAND_NAME
    ):
        """
        初始化邮件发送器
        :param sender_email: 发件人邮箱 (例如: your_account@qq.com)
        :param auth_code: 邮箱授权码/应用专用密码 (非网页登录密码)
        :param smtp_host: 自定义 SMTP 服务器，留空则根据邮箱后缀自动匹配
        :param smtp_port: 自定义 SMTP 端口 (如 465 或 587)，留空则自动匹配
        :param use_ssl: 是否使用 SSL (True 使用 smtplib.SMTP_SSL，False 使用 STARTTLS)
        :param sender_name: 显示的发件人昵称
        """
        self.sender_email = sender_email.strip()
        self.auth_code = auth_code.strip()
        self.sender_name = sender_name

        preset = get_smtp_preset(self.sender_email)
        self.smtp_host = smtp_host or (preset["host"] if preset else "smtp.qq.com")
        self.smtp_port = smtp_port or (preset["port"] if preset else 465)
        if use_ssl is None:
            self.use_ssl = preset["use_ssl"] if preset else (self.smtp_port == 465)
        else:
            self.use_ssl = use_ssl

    @staticmethod
    def _decode_smtp_error(err_val) -> str:
        if isinstance(err_val, bytes):
            for enc in ("utf-8", "gb18030", "latin-1"):
                try:
                    return err_val.decode(enc).strip()
                except Exception:
                    continue
        return str(err_val or "").strip()

    def _connect_and_login(self, timeout: int = 15):
        """建立 SMTP 连接并完成登录认证"""
        if self.use_ssl:
            server = smtplib.SMTP_SSL(self.smtp_host, self.smtp_port, timeout=timeout)
        else:
            server = smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=timeout)
        try:
            if not self.use_ssl:
                server.ehlo()
                server.starttls()
                server.ehlo()
            server.login(self.sender_email, self.auth_code)
            return server
        except Exception:
            try:
                server.quit()
            except Exception:
                pass
            raise

    def verify_auth(self, timeout: int = 10) -> Dict:
        """仅测试 SMTP 端口与账号授权码登录认证，不发送邮件"""
        if not self.sender_email or not self.auth_code:
            return {"success": False, "code": 0, "msg": "发件邮箱或授权码为空"}
        server = None
        try:
            server = self._connect_and_login(timeout=timeout)
            return {"success": True, "code": 235, "msg": f"{self.smtp_host}:{self.smtp_port} 身份认证通过"}
        except smtplib.SMTPAuthenticationError as e:
            detail = self._decode_smtp_error(getattr(e, "smtp_error", ""))
            detail_tip = f" ({detail})" if detail else ""
            return {
                "success": False,
                "code": e.smtp_code,
                "msg": f"邮箱身份验证失败(代码 {e.smtp_code}{detail_tip}): 请检查是否已开启 POP3/SMTP 服务并更新最新专用授权码（非登录密码）",
            }
        except Exception as e:
            return {"success": False, "code": -1, "msg": f"SMTP 连接异常: {str(e)}"}
        finally:
            if server:
                try:
                    server.quit()
                except Exception:
                    pass

    def send(
        self,
        receiver_emails: Union[str, List[str]],
        subject: str,
        content_html: str,
        content_text: Optional[str] = None,
        attachments: Optional[List[str]] = None,
        timeout: int = 15
    ) -> Dict:
        """
        发送邮件 (同步方法)
        :param receiver_emails: 接收人邮箱，支持字符串或列表
        :param subject: 邮件主题
        :param content_html: HTML 富文本内容
        :param content_text: 纯文本备用内容 (若客户端不支持 HTML)
        :param attachments: 附件文件路径列表 (如 ['.xlsx', '.csv'])
        :param timeout: 超时时间 (秒)
        :return: {"success": bool, "msg": str}
        """
        if isinstance(receiver_emails, str):
            receivers = [r.strip() for r in re.split(r"[,，;；]+", receiver_emails) if r.strip()]
        else:
            receivers = [r.strip() for r in (receiver_emails or []) if str(r).strip()]

        if not receivers:
            return {"success": False, "error_type": "local_error", "msg": "接收人邮箱列表不能为空"}

        # 1. 组装 MIME 邮件
        msg = MIMEMultipart("mixed")
        msg["From"] = formataddr((Header(self.sender_name, "utf-8").encode(), self.sender_email))
        msg["To"] = ", ".join(receivers)
        msg["Subject"] = Header(subject, "utf-8").encode()
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain=self.sender_email.split("@")[-1])

        # 2. 正文容器 (alternative: 支持同时提供纯文本和 HTML 供客户端按能力渲染)
        body_part = MIMEMultipart("alternative")
        if content_text:
            body_part.attach(MIMEText(content_text, "plain", "utf-8"))
        if content_html:
            body_part.attach(MIMEText(content_html, "html", "utf-8"))
        msg.attach(body_part)

        # 3. 添加附件
        if attachments:
            for file_path in attachments:
                if not os.path.exists(file_path):
                    continue
                file_name = os.path.basename(file_path)
                try:
                    with open(file_path, "rb") as f:
                        attachment = MIMEApplication(f.read())
                    # 避免附件文件名中文乱码 (RFC 2231 / UTF-8)
                    attachment.add_header(
                        "Content-Disposition",
                        "attachment",
                        filename=("utf-8", "", file_name)
                    )
                    msg.attach(attachment)
                except Exception as e:
                    return {
                        "success": False,
                        "error_type": "local_error",
                        "msg": f"读取附件 {file_name} 失败: {str(e)}",
                    }

        # 4. 连接 SMTP 服务器并发送
        server = None
        try:
            server = self._connect_and_login(timeout=timeout)
            server.sendmail(self.sender_email, receivers, msg.as_string())
            return {"success": True, "msg": f"邮件已成功发送至: {', '.join(receivers)}"}
        except smtplib.SMTPAuthenticationError as e:
            detail = self._decode_smtp_error(getattr(e, "smtp_error", ""))
            detail_tip = f" - {detail}" if detail else ""
            return {
                "success": False,
                "smtp_code": int(getattr(e, "smtp_code", 0) or 0),
                "error_type": "auth",
                "msg": f"邮箱身份验证失败(代码 {e.smtp_code}{detail_tip}): 请检查发件邮箱与授权码是否正确，注意须使用专用授权码而非登录密码。"
            }
        except smtplib.SMTPResponseException as e:
            smtp_code = int(getattr(e, "smtp_code", 0) or 0)
            detail = self._decode_smtp_error(getattr(e, "smtp_error", ""))
            err_msg = f"SMTP 响应异常(代码 {smtp_code}{f' - {detail}' if detail else ''})"
            err_type = "rate_limit" if is_smtp_rate_limit_error(smtp_code, detail) else "smtp_error"
            return {
                "success": False,
                "smtp_code": smtp_code,
                "error_type": err_type,
                "msg": err_msg,
            }
        except Exception as e:
            err_str = str(e)
            err_type = "rate_limit" if is_smtp_rate_limit_error(0, err_str) else "network"
            return {"success": False, "smtp_code": 0, "error_type": err_type, "msg": f"发送异常: {err_str}"}
        finally:
            if server:
                try:
                    server.quit()
                except Exception:
                    pass


_RATE_LIMIT_KEYWORDS = (
    "rate",
    "limit",
    "too many",
    "too frequent",
    "frequency",
    "freq",
    "quota",
    "throttl",
    "dt:spm",
    "anti-spam",
    "spam",
    "限流",
    "频率",
    "超限",
    "上限",
    "退信",
    "限制",
)


def is_smtp_rate_limit_error(smtp_code: int = 0, message: str = "") -> bool:
    """Detect whether an SMTP failure indicates sender throttling/rate-limiting."""
    if int(smtp_code or 0) in (421, 450, 451, 452, 454, 554):
        return True
    msg_lower = str(message or "").lower()
    return any(kw in msg_lower for kw in _RATE_LIMIT_KEYWORDS)


def _split_email_auth_line(line: str, fallback_auth: str = "") -> Optional[Tuple[str, str]]:
    """Parse a single `email,auth_code` / `email:auth_code` / `email|auth_code` entry."""
    raw = str(line or "").strip()
    if not raw or raw.startswith("#"):
        return None
    parts = re.split(r"[,:|｜\s]+", raw, maxsplit=1)
    email_addr = parts[0].strip()
    if "@" not in email_addr:
        return None
    code = parts[1].strip() if len(parts) > 1 and parts[1].strip() else fallback_auth.strip()
    if not code:
        return None
    return email_addr, code


def parse_sender_accounts(
    sender_email: str = "",
    auth_code: str = "",
    sender_pool: Any = None,
) -> List[Dict[str, str]]:
    """
    Build an ordered, deduplicated list of `{sender_email, auth_code}` accounts.
    Supports single or comma-separated primary fields plus multi-line or structured `sender_pool`.
    """
    accounts: List[Dict[str, str]] = []
    seen: set = set()

    def _add(email_val: str, auth_val: str) -> None:
        e = str(email_val or "").strip()
        a = str(auth_val or "").strip()
        if not e or "@" not in e or not a:
            return
        key = e.lower()
        if key in seen:
            return
        seen.add(key)
        accounts.append({"sender_email": e, "auth_code": a})

    primary_emails = [p.strip() for p in re.split(r"[,;；\n]+", str(sender_email or "")) if p.strip()]
    primary_auths = [p.strip() for p in re.split(r"[,;；\n]+", str(auth_code or "")) if p.strip()]
    default_auth = primary_auths[0] if primary_auths else ""

    for idx, email_item in enumerate(primary_emails):
        auth_item = primary_auths[idx] if idx < len(primary_auths) else default_auth
        _add(email_item, auth_item)

    if isinstance(sender_pool, list):
        for item in sender_pool:
            if isinstance(item, dict):
                e = item.get("sender_email") or item.get("email") or ""
                a = item.get("auth_code") or item.get("password") or default_auth
                _add(str(e), str(a))
            elif isinstance(item, str):
                parsed = _split_email_auth_line(item, fallback_auth=default_auth)
                if parsed:
                    _add(parsed[0], parsed[1])
    elif isinstance(sender_pool, str) and sender_pool.strip():
        for raw_line in re.split(r"[\r\n;；]+", sender_pool):
            parsed = _split_email_auth_line(raw_line, fallback_auth=default_auth)
            if parsed:
                _add(parsed[0], parsed[1])

    return accounts


@dataclass
class SenderAccountState:
    sender_email: str
    auth_code: str
    sent_count: int = 0
    fail_count: int = 0
    cooldown_until: float = 0.0
    last_used_ts: float = 0.0
    last_error: str = ""
    last_error_type: str = ""
    last_status: str = "ready"


class EmailSenderPool:
    """
    Round-robin rotating sender pool with immediate rate-limit / failure failover.
    When an active sender hits SMTP throttling or failure, it is placed into cooldown
    and sending immediately fails over to the next healthy mailbox in the same call.
    """

    def __init__(
        self,
        accounts: List[Dict[str, str]],
        sender_name: str = DEFAULT_BRAND_NAME,
        sender_cls: Type[EmailSender] = EmailSender,
        cooldown_seconds_rate_limit: int = 1800,
        cooldown_seconds_auth: int = 3600,
        cooldown_seconds_error: int = 300,
        now_fn: Any = time.time,
    ):
        self.accounts: List[SenderAccountState] = [
            SenderAccountState(sender_email=a["sender_email"], auth_code=a["auth_code"])
            for a in (accounts or [])
            if a.get("sender_email") and a.get("auth_code")
        ]
        self.sender_name = sender_name
        self.sender_cls = sender_cls
        self.cooldown_seconds_rate_limit = int(cooldown_seconds_rate_limit)
        self.cooldown_seconds_auth = int(cooldown_seconds_auth)
        self.cooldown_seconds_error = int(cooldown_seconds_error)
        self.now_fn = now_fn
        self._cursor: int = 0
        self.last_used_email: str = ""
        self._lock = threading.Lock()

    @classmethod
    def from_config(
        cls,
        sender_email: str = "",
        auth_code: str = "",
        sender_pool: Any = None,
        sender_name: str = DEFAULT_BRAND_NAME,
        sender_cls: Type[EmailSender] = EmailSender,
    ) -> "EmailSenderPool":
        accounts = parse_sender_accounts(sender_email=sender_email, auth_code=auth_code, sender_pool=sender_pool)
        return cls(accounts=accounts, sender_name=sender_name, sender_cls=sender_cls)

    def _classify_failure(self, res: Dict[str, Any]) -> Tuple[str, int]:
        err_type = str(res.get("error_type") or "")
        code = int(res.get("smtp_code", 0) or 0)
        msg = str(res.get("msg") or "")
        if not err_type:
            if code in (535, 550) or "身份验证失败" in msg or "无权" in msg:
                err_type = "auth"
            elif is_smtp_rate_limit_error(code, msg):
                err_type = "rate_limit"
            else:
                err_type = "smtp_error"
        if err_type == "rate_limit":
            return err_type, self.cooldown_seconds_rate_limit
        if err_type == "auth":
            return err_type, self.cooldown_seconds_auth
        return err_type, self.cooldown_seconds_error

    def send_with_failover(
        self,
        receiver_emails: Union[str, List[str]],
        subject: str,
        content_html: str,
        content_text: Optional[str] = None,
        attachments: Optional[List[str]] = None,
        timeout: int = 15,
    ) -> Dict[str, Any]:
        if not self.accounts:
            return {"success": False, "msg": "未配置任何有效发件邮箱与授权码", "failed_senders": []}

        with self._lock:
            now = float(self.now_fn())
            n = len(self.accounts)
            ordered_indices = [(self._cursor + offset) % n for offset in range(n)]
            healthy_indices = [idx for idx in ordered_indices if now >= self.accounts[idx].cooldown_until]

            if not healthy_indices:
                earliest_acc = min(self.accounts, key=lambda a: a.cooldown_until)
                wait_sec = max(1, int(earliest_acc.cooldown_until - now))
                return {
                    "success": False,
                    "all_cooling": True,
                    "msg": f"全部 {n} 个发件邮箱当前均在限流/冷却期中（最快约 {wait_sec}s 后恢复: {earliest_acc.sender_email}）",
                    "failed_senders": [
                        {"sender_email": a.sender_email, "msg": a.last_error, "error_type": a.last_error_type}
                        for a in self.accounts
                    ],
                    "pool_snapshot": self._build_status_snapshot_unlocked(),
                }

        failed_attempts: List[Dict[str, str]] = []
        for idx in healthy_indices:
            acc = self.accounts[idx]
            sender = self.sender_cls(
                sender_email=acc.sender_email,
                auth_code=acc.auth_code,
                sender_name=self.sender_name,
            )
            res = sender.send(
                receiver_emails=receiver_emails,
                subject=subject,
                content_html=content_html,
                content_text=content_text,
                attachments=attachments,
                timeout=timeout,
            )
            res_dict = res or {}
            if res_dict.get("error_type") == "local_error":
                with self._lock:
                    snapshot = self._build_status_snapshot_unlocked()
                return {
                    **res_dict,
                    "success": False,
                    "all_cooling": False,
                    "failed_senders": failed_attempts,
                    "pool_snapshot": snapshot,
                }
            with self._lock:
                acc.last_used_ts = float(self.now_fn())
                if res_dict.get("success"):
                    acc.sent_count += 1
                    acc.cooldown_until = 0.0
                    acc.last_error = ""
                    acc.last_error_type = ""
                    acc.last_status = "ok"
                    self.last_used_email = acc.sender_email
                    self._cursor = (idx + 1) % n
                    return {
                        **res_dict,
                        "sender_email": acc.sender_email,
                        "failover_count": len(failed_attempts),
                        "failed_senders": failed_attempts,
                        "pool_snapshot": self._build_status_snapshot_unlocked(),
                    }

                err_msg = res_dict.get("msg", "未知错误")
                err_type, cooldown_sec = self._classify_failure(res_dict)
                acc.fail_count += 1
                acc.cooldown_until = float(self.now_fn()) + cooldown_sec
                acc.last_error = err_msg
                acc.last_error_type = err_type
                acc.last_status = "cooling"
                self._cursor = (idx + 1) % n
                failed_attempts.append(
                    {
                        "sender_email": acc.sender_email,
                        "error_type": err_type,
                        "cooldown_seconds": str(cooldown_sec),
                        "msg": err_msg,
                    }
                )

        with self._lock:
            snapshot = self._build_status_snapshot_unlocked()
        summary_err = "；".join(f"{f['sender_email']}: {f['msg']}" for f in failed_attempts)
        return {
            "success": False,
            "all_cooling": True,
            "msg": f"本轮尝试 {len(failed_attempts)} 个发件邮箱均失败（{summary_err}）",
            "failed_senders": failed_attempts,
            "pool_snapshot": snapshot,
        }

    def verify_pool(self, timeout: int = 10) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for acc in self.accounts:
            sender = self.sender_cls(
                sender_email=acc.sender_email,
                auth_code=acc.auth_code,
                sender_name=self.sender_name,
            )
            res = sender.verify_auth(timeout=timeout)
            results.append(
                {
                    "sender_email": acc.sender_email,
                    "success": bool(res.get("success")),
                    "code": res.get("code", 0),
                    "msg": res.get("msg", ""),
                }
            )
        return results

    def _build_status_snapshot_unlocked(self) -> Dict[str, Any]:
        now = float(self.now_fn())
        accounts_info = []
        healthy_count = 0
        cooling_count = 0
        for acc in self.accounts:
            rem_sec = max(0, int(acc.cooldown_until - now))
            is_cooling = rem_sec > 0
            if is_cooling:
                cooling_count += 1
            else:
                healthy_count += 1
            accounts_info.append(
                {
                    "sender_email": acc.sender_email,
                    "status": "cooling" if is_cooling else acc.last_status,
                    "sent_count": acc.sent_count,
                    "fail_count": acc.fail_count,
                    "cooldown_remaining_sec": rem_sec,
                    "last_error": acc.last_error,
                    "last_error_type": acc.last_error_type,
                }
            )
        next_sender = ""
        if self.accounts:
            n = len(self.accounts)
            for offset in range(n):
                candidate = self.accounts[(self._cursor + offset) % n]
                if now >= candidate.cooldown_until:
                    next_sender = candidate.sender_email
                    break
        return {
            "total": len(self.accounts),
            "healthy": healthy_count,
            "cooling": cooling_count,
            "last_used_email": self.last_used_email,
            "next_sender_email": next_sender,
            "accounts": accounts_info,
        }

    def get_status_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return self._build_status_snapshot_unlocked()


def _coerce_int_flag(val: Any, default: int = -1) -> int:
    """Safely convert int-like DB/dict status flags (-1/0/1) to int."""
    if val is None or val == "":
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def render_task_report_html(
    platform_name: str,
    keyword: str,
    total_count: int,
    start_time: str,
    end_time: str,
    sample_notes: Optional[List[Dict]] = None
) -> str:
    """采集完成汇总邮件（与监控速报同一套移动端卡片风格）。"""
    cards_html = ""
    for idx, note in enumerate((sample_notes or [])[:10], 1):
        title = html.escape(str(note.get("title") or note.get("desc") or "无标题"))
        author = html.escape(str(note.get("nickname") or "未知"))
        liked = html.escape(str(note.get("liked_count") or "0"))
        url = html.escape(str(note.get("note_url") or "#"), quote=True)
        cards_html += f"""
        <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;padding:14px;margin-bottom:10px;">
            <a href="{url}" target="_blank" style="display:block;font-size:18px;font-weight:800;color:#111827;text-decoration:none;line-height:1.4;">{idx}. {title}</a>
            <div style="margin-top:6px;font-size:11px;color:#9ca3af;">博主 {author} · 👍 {liked}</div>
        </div>
        """
    if not cards_html:
        cards_html = '<div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;padding:14px;color:#9ca3af;font-size:13px;">本批暂无样本</div>'

    safe_platform = html.escape(str(platform_name or "").upper())
    safe_keyword = html.escape(str(keyword or ""))
    safe_total = html.escape(str(total_count))
    safe_start = html.escape(str(start_time or ""))
    safe_end = html.escape(str(end_time or ""))
    shown = min(len(sample_notes or []), 10)

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
    </head>
    <body style="margin: 0; padding: 12px; background-color: #f6f7f9; font-family: -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; -webkit-text-size-adjust: 100%;">
        <div style="max-width: 600px; width: 100%; margin: 0 auto;">
            <div style="font-size: 20px; font-weight: 800; color: #111827; line-height: 1.3; padding: 6px 2px 2px;">{safe_total} 条采集完成</div>
            <div style="font-size: 12px; color: #6b7280; padding: 0 2px 14px;">{safe_start} ~ {safe_end} · {safe_platform}</div>
            {cards_html}
            <div style="font-size: 11px; color: #9ca3af; padding: 2px 2px 8px;">关键词 {safe_keyword} · 仅展示前 {shown} 条 · 明细见附件</div>
        </div>
    </body>
    </html>
    """


def _compact_email_snippet(text: Optional[str], max_len: int = 18) -> str:
    """清理换行与多余空白，并截断为适合手机端邮件标题/摘要展示的短文本。"""
    cleaned = " ".join(str(text or "").split()).strip()
    if not cleaned:
        return ""
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[:max_len].rstrip() + "…"


def _summarize_monitor_notes(
    new_notes: Optional[List[Dict]],
    keyword: str,
    enable_ai_tag: Optional[bool] = None,
) -> Dict:
    """统计监控批次中的真实用户声音、位置分布与优先线索标题。"""
    notes = new_notes or []
    total = len(notes)

    ai_tagged_notes = [n for n in notes if _coerce_int_flag(n.get("has_real_user_voice", -1)) in (0, 1)]
    if enable_ai_tag is None:
        use_ai = bool(ai_tagged_notes)
    else:
        use_ai = bool(enable_ai_tag)

    def _is_note_real(n: Dict) -> bool:
        hv = _coerce_int_flag(n.get("has_real_user_voice", -1))
        if hv in (0, 1):
            return hv == 1
        if _coerce_int_flag(n.get("creator_is_insurance_sales", -1)) == 1:
            return False
        return n.get("quality_tag") == "real_user"

    def _is_note_marketing(n: Dict) -> bool:
        if _is_note_real(n):
            return False
        if _coerce_int_flag(n.get("creator_is_insurance_sales", -1)) == 1:
            return True
        ai_mkt = _coerce_int_flag(n.get("ai_is_marketing", -1))
        if ai_mkt == 1:
            return True
        if ai_mkt == -1 and n.get("quality_tag") == "peer_marketing":
            return True
        return False

    ai_used_strict = bool(use_ai and ai_tagged_notes)
    real_notes = [n for n in notes if _is_note_real(n)]
    mkt_cnt = sum(1 for n in notes if _is_note_marketing(n))

    if ai_used_strict:
        both_cnt = 0
        post_only_cnt = 0
        comm_only_cnt = 0
        for n in real_notes:
            loc = n.get("real_user_voice_location") or ""
            has_post = "帖子" in loc
            has_comm = "评论" in loc
            if has_post and has_comm:
                both_cnt += 1
            elif has_post:
                post_only_cnt += 1
            elif has_comm:
                comm_only_cnt += 1

        loc_parts = []
        if both_cnt:
            loc_parts.append(f"帖子+评论区 {both_cnt}")
        if post_only_cnt:
            loc_parts.append(f"帖子 {post_only_cnt}")
        if comm_only_cnt:
            loc_parts.append(f"评论区 {comm_only_cnt}")
        loc_summary = f"（{' / '.join(loc_parts)}）" if loc_parts else ""

        if (post_only_cnt + both_cnt > 0) and (comm_only_cnt + both_cnt > 0):
            loc_hint = "帖子+评论区"
        elif post_only_cnt > 0:
            loc_hint = "帖子"
        elif comm_only_cnt > 0:
            loc_hint = "评论区"
        else:
            loc_hint = ""
    else:
        loc_summary = ""
        loc_hint = ""

    lead_notes = real_notes if real_notes else notes
    lead_preview = (
        _compact_email_snippet(
            lead_notes[0].get("title") or lead_notes[0].get("desc") or "查看详情",
            max_len=18,
        )
        if lead_notes
        else "暂无内容"
    )
    first_kw = re.split(r"[,，]", str(keyword or ""))[0].strip()
    kw_short = _compact_email_snippet(first_kw, max_len=16) or "监控任务"

    return {
        "notes": notes,
        "total": total,
        "ai_used_strict": ai_used_strict,
        "real_notes": real_notes,
        "real_cnt": len(real_notes),
        "mkt_cnt": mkt_cnt,
        "loc_summary": loc_summary,
        "loc_hint": loc_hint,
        "lead_preview": lead_preview,
        "kw_short": kw_short,
    }


def _format_ordinal(n: int) -> str:
    """将正整数格式化为英文序数后缀（1 -> 1st, 2 -> 2nd, 3 -> 3rd, 11 -> 11th）。"""
    num = max(1, int(n or 1))
    if 11 <= (num % 100) <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(num % 10, "th")
    return f"{num}{suffix}"


def build_monitor_email_subject_and_preview(
    new_notes: Optional[List[Dict]],
    keyword: str,
    is_ongoing: bool = False,
    batch_num: int = 1,
    enable_ai_tag: Optional[bool] = None,
    check_time: str = "",
    send_seq: Optional[int] = None,
) -> Dict[str, str]:
    """
    生成适合手机邮箱客户端阅读的精炼邮件标题 (Subject)、隐藏首行摘要 (Preheader) 与纯文本正文。
    标题统一格式：{real_cnt}条UGC声音-{ordinal}-{keyword}（无真实声音时填 0）。
    """
    stats = _summarize_monitor_notes(new_notes, keyword, enable_ai_tag=enable_ai_tag)
    notes = stats["notes"]
    total = stats["total"]
    real_cnt = stats["real_cnt"]
    real_notes = stats["real_notes"]
    mkt_cnt = stats["mkt_cnt"]
    ai_used_strict = stats["ai_used_strict"]
    loc_summary = stats["loc_summary"]
    kw_short = stats["kw_short"]

    seq_num = max(1, int(send_seq if send_seq is not None else batch_num or 1))
    ordinal_str = _format_ordinal(seq_num)
    # 标题只给数量与批次，不再堆关键词（手机上标题会被截断）
    subject = f"{total}条线索-{ordinal_str}-{kw_short}"
    time_label = check_time or "本次巡检"

    if real_cnt > 0:
        from tools.local_ai_tagger import resolve_note_voice_comments_list

        text_lines = []
        for idx, n in enumerate(real_notes[:3], 1):
            loc_val = n.get("real_user_voice_location") or "主帖"
            snippet = _compact_email_snippet(n.get("title") or n.get("desc") or "无标题", max_len=24)
            text_lines.append(f"{idx}. [{loc_val}] {snippet}")
            for vc in resolve_note_voice_comments_list(n)[:1]:
                c_txt = _compact_email_snippet(vc.get("content") or "", max_len=50)
                text_lines.append(f"   💬 {vc.get('username') or '客户'}: {c_txt}")
        preheader = f"{real_cnt} 条真实发声 · {total} 条线索 · {time_label}"
        content_text = (
            f"{total} 条线索（其中真实发声 {real_cnt} 条，{time_label}）：\n"
            + "\n".join(text_lines)
            + "\n\n邮件正文点击标题即可打开原帖。"
        )
    else:
        preheader = f"{total} 条线索 · {time_label}"
        content_text = f"{total} 条线索，本批暂未识别出真实客户发声，可到控制台查看明细。"

    return {
        "subject": subject,
        "preheader": preheader,
        "content_text": content_text,
    }


_INSURANCE_TYPE_HTML_STYLES: Dict[str, Tuple[str, str, str, str]] = {
    "健康险": ("#d1fae5", "#065f46", "#a7f3d0", "💚"),
    "意外险": ("#ffedd5", "#c2410c", "#fed7aa", "🛡️"),
    "医疗险": ("#dcfce7", "#15803d", "#bbf7d0", "🏥"),
    "寿险": ("#ede9fe", "#5b21b6", "#ddd6fe", "☂️"),
    "投资保险": ("#fef3c7", "#b45309", "#fde68a", "💰"),
    "宠物险": ("#fce7f3", "#9d174d", "#fbcfe8", "🐾"),
    "财产险": ("#e0f2fe", "#0369a1", "#bae6fd", "🏠"),
    "车险": ("#dbeafe", "#1e40af", "#bfdbfe", "🚗"),
    "非保险": ("#f1f5f9", "#64748b", "#cbd5e1", ""),
    "未明确": ("#f1f5f9", "#64748b", "#cbd5e1", ""),
}


def _render_insurance_type_pills(ins_type_val: str, is_card: bool = False) -> str:
    """Render styled HTML pills for resolved insurance category/categories."""
    raw = (ins_type_val or "").strip()
    if not raw or raw == "-":
        return "" if is_card else '<span style="color: #94a3b8; font-size: 12px;">-</span>'
    parts = [p.strip() for p in re.split(r"[、,/]+", raw) if p.strip()]
    if not parts:
        return "" if is_card else '<span style="color: #94a3b8; font-size: 12px;">-</span>'
    pills = []
    for part in parts:
        bg, fg, bd, icon = _INSURANCE_TYPE_HTML_STYLES.get(
            part, ("#eff6ff", "#1d4ed8", "#bfdbfe", "🏷️")
        )
        prefix = f"{icon} " if icon else ""
        if is_card:
            pills.append(
                f'<span style="font-size: 11px; background: {bg}; color: {fg}; padding: 2px 6px; '
                f'border-radius: 4px; font-weight: 600; margin-right: 6px; border: 1px solid {bd};">'
                f'{prefix}险种:{html.escape(part)}</span>'
            )
        else:
            pills.append(
                f'<span style="display: inline-block; background: {bg}; color: {fg}; border: 1px solid {bd}; '
                f'padding: 2px 7px; border-radius: 4px; font-weight: 600; font-size: 11px; '
                f'white-space: nowrap; margin: 1px 2px;">{prefix}{html.escape(part)}</span>'
            )
    return "".join(pills)


def _affluence_style(score: int) -> Optional[tuple]:
    """消费潜力档位样式（bg, fg, border, 档位文字）。"""
    if score >= 80:
        return ("#fee2e2", "#b91c1c", "#fecaca", "高")
    if score >= 60:
        return ("#ffedd5", "#c2410c", "#fed7aa", "较高")
    if score >= 40:
        return ("#fef9c3", "#a16207", "#fde68a", "中")
    if score >= 0:
        return ("#f1f5f9", "#475569", "#e2e8f0", "低")
    return None


def _affluence_grade(score: int) -> Optional[tuple]:
    """经济条件推测等级 S/A/B/C/D（bg, fg, border, 等级）。"""
    if score >= 80:
        return ("#fee2e2", "#b91c1c", "#fecaca", "S")
    if score >= 60:
        return ("#ffedd5", "#c2410c", "#fed7aa", "A")
    if score >= 40:
        return ("#fef9c3", "#a16207", "#fde68a", "B")
    if score >= 20:
        return ("#e0f2fe", "#0369a1", "#bae6fd", "C")
    if score >= 0:
        return ("#f1f5f9", "#475569", "#e2e8f0", "D")
    return None


# 邮件正文配色：普通内容统一蓝色，真实线索内容统一红色
C_TEXT_NORMAL = "#2563eb"
C_TEXT_LEAD = "#dc2626"


def _body_preview(
    text: str, max_lines: int = 5, chars_per_line: int = 24
) -> Tuple[str, str, bool]:
    """按手机卡片约 24 字/行估算，把正文截到 max_lines 行。

    返回 (预览文本, 剩余正文, 是否被折叠)。折叠时“剩余正文”紧接预览截断处，
    展开后是接力续写，而不是从头再放一遍全文。
    """
    raw = str(text or "")
    if not raw.strip():
        return "", "", False
    raw = raw.replace("\r\n", "\n")
    lines = raw.split("\n")
    kept: List[str] = []
    used = 0
    pos = 0
    for line_idx, ln in enumerate(lines):
        seg_len = len(ln) + (1 if line_idx < len(lines) - 1 else 0)
        wrap = max(1, -(-max(len(ln.strip()), 1) // chars_per_line))
        if used + wrap <= max_lines:
            kept.append(ln)
            used += wrap
            pos += seg_len
            continue
        remain = max_lines - used
        if remain <= 0:
            return "\n".join(kept).rstrip(), raw[pos:].lstrip("\n"), True
        cut = remain * chars_per_line
        kept.append(ln[:cut].rstrip() + "…")
        pos += cut
        return "\n".join(kept), raw[pos:].lstrip("\n"), True
    return "\n".join(kept), "", False


def _insurance_tag_html(raw: str, font_size: int = 11) -> str:
    """相关险种：带底色的标签；未明确/非保险用灰色。"""
    val = str(raw or "").strip()
    if val in ("", "-", "—", "非保险"):
        val = "未明确"
    bg, fg, bd = "#f1f5f9", "#94a3b8", "#e2e8f0"
    for name, style in _INSURANCE_TYPE_HTML_STYLES.items():
        if val.startswith(name):
            bg, fg, bd = style[0], style[1], style[2]
            break
    return (
        f'<span style="display:inline-block;background:{bg};color:{fg};border:1px solid {bd};'
        f'padding:1px 6px;border-radius:10px;font-size:{font_size}px;font-weight:600;white-space:nowrap;">'
        f'{html.escape(val)}</span>'
    )


def _lookup_comment_affluence_map(db_path: Optional[Any], note_id: str) -> Dict[str, Dict[str, Any]]:
    """取某条笔记下已评分评论者的经济条件：{昵称: {"score": 40, "grade": "B", "reason": "…"}}。"""
    if not db_path or not note_id:
        return {}
    try:
        import sqlite3

        conn = sqlite3.connect(str(db_path), timeout=5)
        try:
            rows = conn.execute(
                "SELECT nickname, affluence_score, affluence_reason FROM xhs_note_comment "
                "WHERE note_id = ? AND affluence_score >= 0",
                (str(note_id),),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return {}

    out: Dict[str, Dict[str, Any]] = {}
    for nickname, score, reason in rows:
        grade = _affluence_grade(int(score or 0))
        if not grade:
            continue
        out[str(nickname or "")] = {
            "score": int(score or 0),
            "grade": grade[3],
            "style": grade,
            "reason": str(reason or "").strip(),
        }
    return out


def render_monitor_new_notes_html(
    keyword: str,
    platform_name: str,
    new_notes: List[Dict],
    check_time: str,
    is_ongoing: bool = False,
    batch_num: int = 1,
    attachment_filename: str = "",
    show_ai_voice_col: Optional[bool] = None,
    preheader_text: str = "",
    show_insurance_col: Optional[bool] = None,
    show_voice_time_col: Optional[bool] = None,
    show_voice_comments_col: Optional[bool] = None,
    db_path: Optional[Any] = None,
    show_insurance_type_col: Optional[bool] = None,
    show_affluence_col: Optional[bool] = None,
) -> str:
    """渲染实时监控发现新笔记的速报邮件 (高可读性宽屏汇总表 + 真实客户评论卡片 + Excel 附件提示)"""
    from pathlib import Path
    from tools.local_ai_tagger import (
        _parse_ts_ms_and_str,
        format_insurance_sales_label,
        format_insurance_type_label,
        format_real_user_voice_label,
        resolve_note_all_comments_list,
        resolve_note_voice_comments_list,
        resolve_note_voice_times_display,
    )

    db_path_obj = Path(db_path) if db_path else None

    if show_ai_voice_col is None:
        use_ai_col = any(_coerce_int_flag(n.get("has_real_user_voice", -1)) in (0, 1) for n in (new_notes or []))
    else:
        use_ai_col = bool(show_ai_voice_col)

    if show_insurance_col is None:
        use_insurance_col = any(_coerce_int_flag(n.get("creator_is_insurance_sales", -1)) in (0, 1) for n in (new_notes or []))
    else:
        use_insurance_col = bool(show_insurance_col)

    if show_insurance_type_col is None:
        use_insurance_type_col = any(
            _coerce_int_flag((n or {}).get("has_real_user_voice", -1)) == 1
            and bool(((n or {}).get("insurance_type") or "").strip())
            for n in (new_notes or [])
        )
    else:
        use_insurance_type_col = bool(show_insurance_type_col)

    if show_affluence_col is None:
        use_affluence_col = any(_coerce_int_flag((n or {}).get("affluence_score", -1)) >= 0 for n in (new_notes or []))
    else:
        use_affluence_col = bool(show_affluence_col)

    resolved_voice_times = [resolve_note_voice_times_display(n) for n in (new_notes or [])]
    if show_voice_time_col is None:
        use_voice_time_col = bool(use_ai_col or any(bool(t) for t in resolved_voice_times))
    else:
        use_voice_time_col = bool(show_voice_time_col)

    resolved_voice_comments = [
        resolve_note_voice_comments_list(n, db_path=db_path_obj) for n in (new_notes or [])
    ]
    if show_voice_comments_col is None:
        use_voice_comments_col = bool(use_ai_col or any(bool(vc) for vc in resolved_voice_comments))
    else:
        use_voice_comments_col = bool(show_voice_comments_col)

    notes_cards = ""
    table_rows_html = ""
    for idx, n in enumerate(new_notes, 1):
        title_raw = n.get("title") or "（无标题笔记）"
        desc_raw = (n.get("desc") or "").strip()
        # 详情卡片要能看全文；仅对极端长文设上限，避免邮件体积失控
        desc_total_len = len(desc_raw)
        desc_overflow = desc_total_len > 1500
        if desc_overflow:
            desc_raw = desc_raw[:1500] + "……（完整内容请点击标题打开原帖）"
        author_raw = n.get("nickname") or "匿名用户"
        ip_loc_raw = n.get("ip_location") or "未知"
        liked_raw = str(n.get("liked_count") or "0")
        comments_cnt_raw = str(n.get("comment_count") or "0")
        url_raw = n.get("note_url") or "#"
        kw_raw = n.get("source_keyword") or keyword
        _, post_time_str = _parse_ts_ms_and_str(n.get("create_time") or n.get("time"))

        title = html.escape(str(title_raw))
        desc = html.escape(str(desc_raw)).replace("\n", "<br>")
        desc_preview_raw, desc_tail_raw, desc_collapsed = _body_preview(desc_raw, max_lines=5)
        desc_preview = html.escape(desc_preview_raw).replace("\n", "<br>")
        desc_tail = html.escape(desc_tail_raw).replace("\n", "<br>")
        author = html.escape(str(author_raw))
        ip_loc = html.escape(str(ip_loc_raw))
        liked = html.escape(liked_raw)
        comments_cnt = html.escape(comments_cnt_raw)
        url = html.escape(str(url_raw))
        kw_label = html.escape(str(kw_raw))
        post_time_lbl = html.escape(post_time_str or "未知")

        quality_tag = n.get("quality_tag", "normal") or "normal"
        quality_badge = ""
        quality_pill_sm = '<span style="display:inline-block; background:#f1f5f9; color:#475569; padding:1px 5px; border-radius:3px; font-size:11px;">普通</span>'
        if quality_tag == "real_user":
            quality_badge = '<span style="font-size: 11px; background: #dcfce7; color: #15803d; padding: 2px 6px; border-radius: 4px; font-weight: 600; margin-right: 6px; border: 1px solid #bbf7d0;">🎯 真实发声</span>'
            quality_pill_sm = '<span style="display:inline-block; background:#dcfce7; color:#15803d; padding:1px 5px; border-radius:3px; font-size:11px; font-weight:600;">真实发声</span>'
        elif quality_tag == "peer_marketing":
            quality_badge = '<span style="font-size: 11px; background: #fef3c7; color: #b45309; padding: 2px 6px; border-radius: 4px; font-weight: 600; margin-right: 6px; border: 1px solid #fde68a;">📢 疑似营销</span>'
            quality_pill_sm = '<span style="display:inline-block; background:#fef3c7; color:#b45309; padding:1px 5px; border-radius:3px; font-size:11px; font-weight:600;">疑似营销</span>'

        has_voice = _coerce_int_flag(n.get("has_real_user_voice", -1))
        voice_loc = n.get("real_user_voice_location", "") or ""
        ins_flag_num = _coerce_int_flag(n.get("creator_is_insurance_sales", -1))
        post_is_real_voice = (
            ins_flag_num != 1
            and (
                (has_voice == 1 and voice_loc in ("帖子", "帖子和评论区", ""))
                or (has_voice not in (0, 1) and quality_tag == "real_user")
            )
        )
        voice_td_html = ""
        voice_card_badge = ""
        ai_reason_html = ""
        if use_ai_col:
            voice_label = html.escape(format_real_user_voice_label(has_voice, voice_loc))
            ai_reason_raw = (n.get("ai_tag_reason") or "").strip()

            if has_voice == 1:
                if "评论区" in voice_loc and "帖子" not in voice_loc:
                    v_bg, v_fg, v_bd, v_icon = "#e0f2fe", "#0369a1", "#bae6fd", "💬"
                else:
                    v_bg, v_fg, v_bd, v_icon = "#dcfce7", "#15803d", "#bbf7d0", "🎯"
                voice_cell = f'<span style="display: inline-block; background: {v_bg}; color: {v_fg}; border: 1px solid {v_bd}; padding: 2px 7px; border-radius: 4px; font-weight: 600; font-size: 11px; white-space: nowrap;">{v_icon} {voice_label}</span>'
                voice_card_badge = f'<span style="font-size: 11px; background: {v_bg}; color: {v_fg}; padding: 2px 6px; border-radius: 4px; font-weight: 600; margin-right: 6px; border: 1px solid {v_bd};">{v_icon} 真实声音:{voice_label}</span>'
            elif has_voice == 0:
                voice_cell = '<span style="color: #64748b; font-size: 12px;">否</span>'
            else:
                voice_cell = '<span style="color: #94a3b8; font-size: 12px;">-</span>'

            voice_td_html = f'<td style="padding: 10px 8px; text-align: center; font-size: 12px; vertical-align: top;">{voice_cell}</td>'
            if ai_reason_raw:
                ai_reason_html = f'<div style="font-size: 11px; color: #475569; background: #f8fafc; padding: 5px 9px; border-radius: 4px; margin-top: 6px; border-left: 3px solid #94a3b8; line-height: 1.45;">🤖 AI校验: {html.escape(ai_reason_raw)}</div>'

        ins_type_td_html = ""
        ins_type_card_badge = ""
        if use_insurance_type_col:
            ins_type_val = format_insurance_type_label(n.get("insurance_type"), has_voice)
            ins_type_td_html = (
                f'<td style="padding: 10px 8px; text-align: center; font-size: 12px; vertical-align: top;">'
                f'{_render_insurance_type_pills(ins_type_val, is_card=False)}'
                f'</td>'
            )
            ins_type_card_badge = _render_insurance_type_pills(ins_type_val, is_card=True)

        ins_td_html = ""
        ins_card_badge = ""
        ins_reason_html = ""
        if use_insurance_col:
            ins_flag = _coerce_int_flag(n.get("creator_is_insurance_sales", -1))
            ins_lbl = html.escape(format_insurance_sales_label(ins_flag))
            ins_reason_raw = (n.get("creator_insurance_reason") or "").strip()
            if ins_flag == 1:
                ins_cell = f'<span style="display: inline-block; background: #fee2e2; color: #b91c1c; border: 1px solid #fecaca; padding: 2px 7px; border-radius: 4px; font-weight: 700; font-size: 11px; white-space: nowrap;">🚨 {ins_lbl}</span>'
                ins_card_badge = '<span style="font-size: 11px; background: #fee2e2; color: #b91c1c; padding: 2px 6px; border-radius: 4px; font-weight: 700; margin-right: 6px; border: 1px solid #fecaca;">🚨 保险销售</span>'
            elif ins_flag == 0:
                ins_cell = f'<span style="color: #15803d; font-size: 12px; font-weight: 600; white-space: nowrap;">🟢 {ins_lbl}</span>'
                ins_card_badge = '<span style="font-size: 11px; background: #f0fdf4; color: #15803d; padding: 2px 6px; border-radius: 4px; font-weight: 600; margin-right: 6px; border: 1px solid #bbf7d0;">🟢 非保险销售</span>'
            else:
                ins_cell = f'<span style="color: #94a3b8; font-size: 12px;">{ins_lbl}</span>'
            ins_td_html = f'<td style="padding: 10px 8px; text-align: center; font-size: 12px; vertical-align: top;">{ins_cell}</td>'
            if ins_reason_raw:
                ins_reason_html = f'<div style="font-size: 11px; color: #9a3412; background: #fff7ed; padding: 5px 9px; border-radius: 4px; margin-top: 6px; border-left: 3px solid #f97316; line-height: 1.45;">🕵️ 作者画像: {html.escape(ins_reason_raw)}</div>'

        aff_td_html = ""
        aff_card_badge = ""
        aff_reason_html = ""
        if use_affluence_col:
            aff_score = _coerce_int_flag(n.get("affluence_score", -1))
            aff_reason_raw = (n.get("affluence_reason") or "").strip()
            aff_style = None
            if aff_score >= 80:
                aff_style = ("#fee2e2", "#b91c1c", "#fecaca", "高")
            elif aff_score >= 60:
                aff_style = ("#ffedd5", "#c2410c", "#fed7aa", "较高")
            elif aff_score >= 40:
                aff_style = ("#fef9c3", "#a16207", "#fde68a", "中")
            elif aff_score >= 0:
                aff_style = ("#f1f5f9", "#475569", "#e2e8f0", "低")
            if aff_style:
                aff_bg, aff_fg, aff_bd, aff_level = aff_style
                aff_cell = (
                    f'<span title="{html.escape(aff_reason_raw)}" style="display: inline-block; background: {aff_bg}; '
                    f'color: {aff_fg}; border: 1px solid {aff_bd}; padding: 2px 7px; border-radius: 4px; '
                    f'font-weight: 700; font-size: 11px; white-space: nowrap;">💎 {aff_score} · {aff_level}</span>'
                )
                aff_card_badge = (
                    f'<span style="font-size: 11px; background: {aff_bg}; color: {aff_fg}; padding: 2px 6px; '
                    f'border-radius: 4px; font-weight: 700; margin-right: 6px; border: 1px solid {aff_bd};">'
                    f'💎 消费潜力 {aff_score} · {aff_level}</span>'
                )
                if aff_reason_raw:
                    aff_reason_html = (
                        f'<div style="font-size: 11px; color: #9a3412; background: #fffbeb; padding: 5px 9px; '
                        f'border-radius: 4px; margin-top: 6px; border-left: 3px solid #f59e0b; line-height: 1.45;">'
                        f'💎 消费潜力依据: {html.escape(aff_reason_raw)}</div>'
                    )
            else:
                aff_cell = '<span style="color: #94a3b8; font-size: 12px;" title="证据不足或未评估">—</span>'
            aff_td_html = f'<td style="padding: 10px 8px; text-align: center; font-size: 12px; vertical-align: top;">{aff_cell}</td>'

        voice_time_td_html = ""
        voice_time_card_html = ""
        if use_voice_time_col:
            vt_raw = resolved_voice_times[idx - 1]
            if vt_raw:
                vt_lines = [ln.strip() for ln in vt_raw.splitlines() if ln.strip()]
                vt_html_lines = []
                for l_idx, ln in enumerate(vt_lines):
                    safe_ln = html.escape(ln)
                    if l_idx == 0:
                        vt_html_lines.append(
                            f'<div style="color: #dc2626; font-weight: 700; white-space: nowrap;">🕒 {safe_ln}</div>'
                        )
                    else:
                        vt_html_lines.append(
                            f'<div style="color: #dc2626; font-weight: 700; margin-top: 3px; white-space: nowrap;">{safe_ln}</div>'
                        )
                voice_time_cell = "".join(vt_html_lines)
                voice_time_card_html = (
                    '<div style="font-size: 11px; color: #dc2626; font-weight: 700; background: #fef2f2; '
                    'padding: 6px 10px; border-radius: 5px; margin-bottom: 8px; '
                    'border-left: 3px solid #dc2626; line-height: 1.5;">'
                    f'🕒 <strong>真实客户发声时间</strong>:<br>{"<br>".join(html.escape(ln) for ln in vt_lines)}'
                    '</div>'
                )
            else:
                voice_time_cell = '<span style="color: #94a3b8; font-size: 12px;">-</span>'
            voice_time_td_html = f'<td style="padding: 10px 8px; font-size: 11px; line-height: 1.4; vertical-align: top;">{voice_time_cell}</td>'

        voice_comm_list = resolved_voice_comments[idx - 1]
        # 评论者经济条件（等级 + 原因），卡片与汇总表共用，避免重复查询
        c_aff_map = (
            _lookup_comment_affluence_map(db_path_obj, str(n.get("note_id") or ""))
            if (voice_comm_list or "评论" in str(voice_loc)) else {}
        )
        voice_comm_td_html = ""
        voice_comm_card_html = ""
        if use_voice_comments_col:
            if voice_comm_list:
                td_blocks = []
                for c_idx, vc in enumerate(voice_comm_list[:3]):
                    u_name = html.escape(str(vc.get("username") or "匿名用户"))
                    c_ip = html.escape(str(vc.get("ip_location") or "未知"))
                    c_time = html.escape(str(vc.get("time") or "未知时间"))
                    c_body_raw = str(vc.get("content") or "")
                    c_body_short = c_body_raw[:68] + "…" if len(c_body_raw) > 68 else c_body_raw
                    c_body_td = html.escape(c_body_short)
                    top_border = "border-top: 1px dashed #cbd5e1; padding-top: 5px; margin-top: 5px;" if c_idx > 0 else ""
                    td_blocks.append(
                        f'<div style="{top_border}">'
                        f'<div style="font-size: 11px; line-height: 1.35; margin-bottom: 2px;">'
                        f'<strong style="color: #0f172a;">👤 {u_name}</strong> '
                        f'<span style="display: inline-block; background: #f1f5f9; color: #475569; padding: 0 4px; border-radius: 3px; font-size: 10px;">📍{c_ip}</span> '
                        f'<span style="color: #dc2626; font-weight: 700; font-size: 10px;">{c_time}</span>'
                        f'</div>'
                        f'<div style="font-size: 12px; color: #1e293b; line-height: 1.45; word-break: break-word;">“{c_body_td}”</div>'
                        f'</div>'
                    )
                if len(voice_comm_list) > 3:
                    td_blocks.append(
                        f'<div style="font-size: 10px; color: #0369a1; margin-top: 4px;">…共 {len(voice_comm_list)} 条真实评论，完整见下方卡片</div>'
                    )
                voice_comm_cell = "".join(td_blocks)

                card_items_html = []
                for vc in voice_comm_list:
                    u_name = html.escape(str(vc.get("username") or "匿名用户"))
                    c_ip = html.escape(str(vc.get("ip_location") or "未知"))
                    c_time = html.escape(str(vc.get("time") or "未知时间"))
                    c_body_full = html.escape(str(vc.get("content") or ""))
                    card_items_html.append(
                        '<div style="background: #ffffff; border: 1px solid #e0f2fe; border-radius: 6px; padding: 8px 10px; margin-top: 6px;">'
                        '<div style="font-size: 12px; color: #334155; margin-bottom: 4px; line-height: 1.4;">'
                        f'<strong style="color: #0f172a;">👤 {u_name}</strong>'
                        f'<span style="display: inline-block; margin-left: 6px; background: #f1f5f9; color: #475569; padding: 1px 6px; border-radius: 4px; font-size: 11px;">📍 {c_ip}</span>'
                        f'<span style="display: inline-block; margin-left: 6px; color: #dc2626; font-weight: 700; font-size: 11px;">🕒 {c_time}</span>'
                        '</div>'
                        f'<div style="font-size: 13px; color: #0f172a; line-height: 1.55; word-break: break-word;">{c_body_full}</div>'
                        '</div>'
                    )
                voice_comm_card_html = (
                    '<div style="background: #f0f9ff; border: 1px solid #bae6fd; border-left: 3px solid #0284c7; '
                    'border-radius: 6px; padding: 8px 10px; margin-bottom: 8px;">'
                    f'<div style="font-size: 12px; font-weight: 700; color: #0369a1;">💬 真实客户评论明细（{len(voice_comm_list)} 条真实需求 · 按时间倒序）</div>'
                    + "".join(card_items_html)
                    + '</div>'
                )
            else:
                voice_comm_cell = '<span style="color: #94a3b8; font-size: 12px;">-</span>'
            voice_comm_td_html = f'<td style="padding: 10px 8px; font-size: 12px; line-height: 1.45; vertical-align: top;">{voice_comm_cell}</td>'

        post_time_meta_td = (
            f'<span style="display: inline-block; margin-left: 6px; color: #dc2626; font-weight: 700;">🕒 发帖:{post_time_lbl}</span>'
            if post_is_real_voice
            else f'<span style="display: inline-block; margin-left: 6px; color: #64748b;">发帖:{post_time_lbl}</span>'
        )
        post_time_meta_card = (
            f'<strong style="color: #dc2626; font-weight: 700;">{post_time_lbl}</strong>'
            if post_is_real_voice
            else post_time_lbl
        )

        # —— 移动端卡片：标题可点，下面四行结构化信息，不再用宽表
        loc_label = "—"
        if has_voice == 1 or quality_tag == "real_user":
            if "帖子和评论区" in voice_loc:
                loc_label = "主帖和评论区"
            elif "评论区" in voice_loc:
                loc_label = "评论区"
            else:
                loc_label = "主帖"

        card_aff_score = _coerce_int_flag(n.get("affluence_score", -1))
        card_aff_style = _affluence_style(card_aff_score)
        aff_line = ""
        if use_affluence_col or use_ai_col:
            if card_aff_style:
                _grade = _affluence_grade(card_aff_score)
                aff_line = (
                    f'<span style="color:#6b7280;">经济条件推测：</span>'
                    f'<span style="display:inline-block;background:{_grade[0]};color:{_grade[1]};'
                    f'border:1px solid {_grade[2]};padding:1px 8px;border-radius:10px;'
                    f'font-size:13px;font-weight:800;">{_grade[3]}</span>'
                )
            else:
                aff_line = '<span style="color:#6b7280;">经济条件推测：</span><span style="color:#cbd5e1;">—</span>'

        type_line = ""
        if use_insurance_type_col and ins_type_val and str(ins_type_val) != "非保险":
            type_line = f'<span style="color:#6b7280;">相关险种：</span>{_insurance_tag_html(str(ins_type_val))}' 

        reason_line = ""
        card_aff_reason = (n.get("affluence_reason") or "").strip()
        if (use_affluence_col or use_ai_col) and card_aff_reason:
            reason_line = (
                f'<span style="color:#6b7280;">经济条件推测原因：</span>'
                f'<span style="color:#334155;">{html.escape(card_aff_reason)}</span>'
            )

        sales_warn = ""
        if ins_flag_num == 1:
            sales_warn = '<div style="margin-top:8px;font-size:12px;color:#b91c1c;font-weight:700;">⚠️ 博主是保险销售（同行内容）</div>'

        # 标题/文案/评论统一规则：普通内容蓝色，真实线索红色
        title_color = C_TEXT_LEAD if has_voice == 1 else C_TEXT_NORMAL

        body_block = ""
        if desc:
            body_color = C_TEXT_LEAD if post_is_real_voice else C_TEXT_NORMAL
            body_weight = "600" if post_is_real_voice else "400"
            body_style = f"font-size:13px;color:{body_color};font-weight:{body_weight};line-height:1.65;"
            if desc_collapsed:
                body_block = (
                    f'<div style="margin-top:8px;{body_style}">{desc_preview}</div>'
                    '<details style="margin-top:2px;">'
                    '<summary style="cursor:pointer;font-size:12px;color:#0369a1;font-weight:700;'
                    'padding:3px 0;outline:none;">'
                    f'▾ 展开全文（还有 {len(desc_tail_raw)} 字 / 共 {desc_total_len} 字）</summary>'
                    f'<div style="margin-top:6px;padding-left:9px;border-left:3px solid #e5e7eb;{body_style}">'
                    f'{desc_tail}</div>'
                    '</details>'
                )
            else:
                body_block = f'<div style="margin-top:8px;{body_style}">{desc}</div>'

        voice_block = ""
        card_comments: List[Dict[str, Any]] = []
        if "评论" in str(voice_loc):
            card_comments = resolve_note_all_comments_list(n, db_path=db_path_obj, max_items=8)
        if not card_comments and voice_comm_list:
            card_comments = [dict(vc, is_voice=True) for vc in voice_comm_list[:4]]
        if card_comments:
            voice_n = sum(1 for c in card_comments if c.get("is_voice"))
            items = []
            for c in card_comments:
                is_lead_comment = bool(c.get("is_voice"))
                u_name = html.escape(str(c.get("username") or c.get("nickname") or "匿名用户"))
                c_ip = html.escape(str(c.get("ip_location") or "未知"))
                c_time_raw = str(c.get("time_str") or c.get("time") or "")
                c_body = str(c.get("content") or "").strip()
                c_body = c_body[:300] + "…" if len(c_body) > 300 else c_body
                c_body = html.escape(c_body).replace("\n", "<br>")

                c_color = C_TEXT_LEAD if is_lead_comment else C_TEXT_NORMAL
                c_weight = "600" if is_lead_comment else "400"
                c_icon = "🎯" if is_lead_comment else "💬"
                time_html = (
                    ' · <strong style="color:' + C_TEXT_LEAD + ';">' + html.escape(c_time_raw) + "</strong>"
                    if c_time_raw else ""
                )

                _ci = c_aff_map.get(str(c.get("username") or c.get("nickname") or "")) or {}
                if _ci.get("style"):
                    _cs = _ci["style"]
                    _reason = f' <span style="color:#94a3b8;">{html.escape(str(_ci.get("reason") or "")[:40])}</span>' if _ci.get("reason") else ""
                    _aff_html = (
                        '<span style="display:block;margin-top:3px;font-size:11px;color:#6b7280;">经济条件推测：'
                        f'<span style="display:inline-block;background:{_cs[0]};color:{_cs[1]};border:1px solid {_cs[2]};'
                        f'padding:0 6px;border-radius:9px;font-weight:800;">{_cs[3]}</span>{_reason}</span>'
                    )
                else:
                    _aff_html = ""

                items.append(
                    '<div style="margin-top:8px;font-size:13px;line-height:1.6;">'
                    f'<span style="color:{c_color};font-weight:{c_weight};">{c_icon} {c_body}</span>'
                    '<span style="display:block;margin-top:2px;font-size:11px;color:#9ca3af;">'
                    f'{u_name} · {c_ip}{time_html}</span>'
                    f'{_aff_html}'
                    '</div>'
                )
            header_hint = (
                f'<div style="margin-top:10px;font-size:11px;color:#6b7280;">'
                f'💬 评论区（{len(card_comments)} 条，真实线索 {voice_n} 条）</div>'
            )
            voice_block = header_hint + "".join(items)

        meta_lines = [
            f'<span style="color:#6b7280;">线索位置：</span><strong style="color:#111827;">{html.escape(loc_label)}</strong>'
        ]
        if type_line:
            meta_lines.append(type_line)
        if aff_line:
            meta_lines.append(aff_line)
        if reason_line:
            meta_lines.append(reason_line)

        loc_cell = html.escape(loc_label) + (" ⚠️同行" if ins_flag_num == 1 else "")
        type_cell = _insurance_tag_html(
            str(ins_type_val) if (use_insurance_type_col and ins_type_val) else "", font_size=10
        )
        _grade = _affluence_grade(card_aff_score)
        aff_cell = (
            f'<span style="display:inline-block;background:{_grade[0]};color:{_grade[1]};'
            f'border:1px solid {_grade[2]};padding:1px 7px;border-radius:10px;'
            f'font-size:12px;font-weight:800;">{_grade[3]}</span>'
            if _grade else '<span style="color:#cbd5e1;">—</span>'
        )
        table_rows_html += f"""
        <tr style="border-bottom:1px solid #f1f5f9;">
            <td style="padding:7px 4px;color:#9ca3af;vertical-align:top;">{idx}</td>
            <td style="padding:7px 4px;vertical-align:top;">
                <a href="{url}" target="_blank" style="color:{title_color};text-decoration:none;font-weight:600;line-height:1.45;">{title}</a>
                <span style="display:block;margin-top:2px;font-size:11px;color:#9ca3af;">↗ 点击查看原帖</span>
            </td>
            <td style="padding:7px 4px;color:#4b5563;font-size:10.5px;line-height:1.3;vertical-align:top;">{loc_cell}</td>
            <td style="padding:7px 4px;color:#4b5563;white-space:nowrap;vertical-align:top;">{type_cell}</td>
            <td style="padding:7px 4px;color:#4b5563;white-space:nowrap;vertical-align:top;">{aff_cell}</td>
        </tr>
        """

        # 主帖下的真实客户评论各摘一行，缩进挂在主帖后面
        if voice_comm_list:
            for vc in voice_comm_list[:3]:
                c_text = " ".join(str(vc.get("content") or "").split())
                c_text = c_text[:26] + "…" if len(c_text) > 26 else c_text
                if not c_text:
                    continue
                c_name = html.escape(str(vc.get("username") or "客户"))
                c_ip = html.escape(str(vc.get("ip_location") or "未知"))
                _c_info = c_aff_map.get(str(vc.get("username") or "")) or {}
                if _c_info.get("style"):
                    _cs = _c_info["style"]
                    c_aff_cell = (
                        f'<span style="display:inline-block;background:{_cs[0]};color:{_cs[1]};'
                        f'border:1px solid {_cs[2]};padding:1px 7px;border-radius:10px;'
                        f'font-size:11px;font-weight:800;">{_cs[3]}</span>'
                    )
                else:
                    c_aff_cell = '<span style="color:#cbd5e1;">—</span>'
                table_rows_html += f"""
        <tr style="border-bottom:1px solid #f7f8fa;">
            <td style="padding:6px 4px;color:#cbd5e1;vertical-align:top;">└</td>
            <td style="padding:6px 4px 6px 16px;vertical-align:top;line-height:1.45;color:#475569;">
                <span style="color:{C_TEXT_LEAD};font-weight:600;">🎯 {html.escape(c_text)}</span>
                <span style="display:block;margin-top:2px;font-size:11px;color:#b6bec9;">{c_name} · {c_ip} · <strong style="color:#dc2626;">{html.escape(str(vc.get("time") or ""))}</strong></span>
            </td>
            <td style="padding:6px 4px;color:#6b7280;white-space:nowrap;vertical-align:top;">评论区</td>
            <td style="padding:6px 4px;color:#6b7280;white-space:nowrap;vertical-align:top;">{type_cell}</td>
            <td style="padding:6px 4px;white-space:nowrap;vertical-align:top;">{c_aff_cell}</td>
        </tr>
        """

        notes_cards += f"""
        <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;padding:14px;margin-bottom:10px;">
            <a href="{url}" target="_blank" style="display:block;font-size:18px;font-weight:800;color:{title_color};text-decoration:none;line-height:1.4;">{idx}. {title}<span style="display:block;margin-top:3px;font-size:11px;font-weight:400;color:#9ca3af;">↗ 点击查看原帖</span></a>
            <div style="margin-top:8px;font-size:12px;color:#4b5563;line-height:1.75;">{'<br>'.join(meta_lines)}</div>
            <div style="margin-top:6px;font-size:11px;color:#9ca3af;">博主 {author} · <strong style="color:#dc2626;">{html.escape(post_time_lbl)}</strong></div>
            {sales_warn}
            {body_block}
            {voice_block}
        </div>
        """

    notes_total = len(new_notes or [])
    real_cnt = sum(1 for n in (new_notes or []) if _coerce_int_flag(n.get("has_real_user_voice", -1)) == 1)
    header_title = (
        f"{notes_total} 条线索 · 第 {max(1, int(batch_num or 1))} 批"
        if is_ongoing
        else f"{notes_total} 条线索 · 汇总"
    )

    has_excel_voice_times = (
        any(bool(((n or {}).get("real_user_voice_times") or "").strip()) for n in (new_notes or []))
        and any(bool(t) for t in resolved_voice_times)
    )
    has_excel_voice_comms = any(bool(vc) for vc in resolved_voice_comments)
    has_excel_insurance_type = bool(use_insurance_type_col)
    summary_stats = _summarize_monitor_notes(new_notes, keyword, enable_ai_tag=use_ai_col)
    effective_preheader = preheader_text or build_monitor_email_subject_and_preview(
        new_notes=new_notes,
        keyword=keyword,
        is_ongoing=is_ongoing,
        batch_num=batch_num,
        enable_ai_tag=use_ai_col,
        check_time=check_time,
    )["preheader"]
    preheader_html = (
        f'<div style="display:none;font-size:1px;line-height:1px;max-height:0px;max-width:0px;'
        f'opacity:0;overflow:hidden;mso-hide:all;">'
        f'{html.escape(effective_preheader)}'
        f'&#847;&zwnj;&nbsp;&#847;&zwnj;&nbsp;&#847;&zwnj;&nbsp;&#847;&zwnj;&nbsp;&#847;&zwnj;&nbsp;'
        f'</div>'
    )

    footnote = f"共 {notes_total} 条"
    if real_cnt:
        footnote += f" · 真实发声 {real_cnt} 条"
    if attachment_filename:
        footnote += " · 明细见附件"

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
    </head>
    <body style="margin: 0; padding: 12px; background-color: #f6f7f9; font-family: -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; -webkit-text-size-adjust: 100%;">
        {preheader_html}
        <div style="max-width: 600px; width: 100%; margin: 0 auto;">
            <div style="font-size: 20px; font-weight: 800; color: #111827; line-height: 1.3; padding: 6px 2px 2px;">{html.escape(header_title)}</div>
            <div style="font-size: 12px; color: #6b7280; padding: 0 2px 14px;">{html.escape(str(check_time))} · {html.escape(platform_name.upper())}</div>
            <div style="font-size:15px;font-weight:800;color:#111827;padding:0 2px 8px;">📋 线索列表</div>
            <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;padding:12px;margin-bottom:16px;">
                <table style="width:100%;border-collapse:collapse;table-layout:fixed;font-size:13px;">
                    <thead>
                        <tr style="color:#6b7280;text-align:left;border-bottom:1px solid #e5e7eb;">
                            <th style="padding:6px 4px;font-weight:600;width:18px;">#</th>
                            <th style="padding:6px 4px;font-weight:600;">内容<span style="font-weight:400;color:#9ca3af;">（点击可跳转原帖）</span></th>
                            <th style="padding:6px 4px;font-weight:600;width:70px;">线索位置</th>
                            <th style="padding:6px 4px;font-weight:600;width:62px;">相关险种</th>
                            <th style="padding:6px 4px;font-weight:600;width:54px;">经济条件推测</th>
                        </tr>
                    </thead>
                    <tbody>{table_rows_html}</tbody>
                </table>
            </div>
            <div style="font-size:15px;font-weight:800;color:#111827;padding:0 2px 8px;">📝 线索详情</div>
            {notes_cards}
            <div style="font-size: 11px; color: #9ca3af; padding: 2px 2px 8px;">{html.escape(footnote)}</div>
        </div>
    </body>
    </html>
    """


def render_auth_expired_html(
    platform_name: str,
    check_time: str,
    webui_url: str = "http://127.0.0.1:8080",
    alert_title: str = "",
    alert_reason: str = "",
    action_steps: Optional[List[str]] = None,
) -> str:
    """渲染登录态失效 / 滑块验证 / 风控暂停告警邮件"""
    effective_title = html.escape(alert_title or "小红书监控登录态失效，已自动暂停任务")
    effective_reason_html = (
        f"系统在 <strong>{html.escape(check_time)}</strong> 执行{html.escape(platform_name)}巡检时，{html.escape(alert_reason)}。"
        if alert_reason
        else (
            f"系统在 <strong>{html.escape(check_time)}</strong> 执行小红书巡检时，"
            "检测到 <strong>登录态 Cookie 已过期失效</strong> 或触发了平台安全验证。"
        )
    )
    steps = action_steps or [
        f'打开电脑浏览器访问 {DEFAULT_BRAND_NAME} 控制台：<a href="{html.escape(webui_url)}" style="color: #2563eb; text-decoration: underline;" target="_blank">{html.escape(webui_url)}</a>',
        "在【爬虫任务】或【实时监控】界面点击 <strong>扫码登录</strong>",
        "使用小红书 App 完成扫码验证后，监控系统将<strong>自动无缝唤醒并恢复巡检</strong>。",
    ]
    steps_html = "\n".join(
        f"<li>{s}</li>" if "<a " in s or "<strong>" in s else f"<li>{html.escape(str(s))}</li>"
        for s in steps
    )

    return f"""
    <!DOCTYPE html>
    <html>
    <head><meta charset="utf-8"></head>
    <body style="margin: 0; padding: 20px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #fef2f2;">
        <div style="max-width: 650px; margin: 0 auto; background: #ffffff; border-radius: 12px; overflow: hidden; border: 1px solid #fecaca; box-shadow: 0 4px 12px rgba(220, 38, 38, 0.08);">
            <div style="background: linear-gradient(135deg, #dc2626 0%, #b91c1c 100%); padding: 24px 28px; color: #ffffff;">
                <div style="font-size: 13px; opacity: 0.9; margin-bottom: 4px;">⚠️ 紧急风控与账号状态告警</div>
                <h2 style="margin: 0; font-size: 22px; font-weight: 700;">{effective_title}</h2>
            </div>
            <div style="padding: 24px 28px;">
                <p style="font-size: 15px; color: #1e293b; line-height: 1.6; margin-top: 0;">
                    {effective_reason_html}
                </p>
                <div style="padding: 14px 18px; background: #fff1f2; border-left: 4px solid #e11d48; border-radius: 6px; margin: 18px 0; font-size: 13px; color: #9f1239; line-height: 1.5;">
                    🛡️ <strong>安全防护说明</strong>：为防止在滑块/异常状态下继续请求导致账号被强制踢下线或加重风控，监控系统已<strong>立即暂停全部抓取</strong>，等待您手动处理完毕后再恢复。
                </div>
                
                <h4 style="color: #1e293b; margin: 18px 0 10px; font-size: 15px;">如何恢复监控？</h4>
                <ol style="font-size: 14px; color: #475569; line-height: 1.8; padding-left: 20px; margin: 0 0 24px;">
                    {steps_html}
                </ol>

                <div style="text-align: center; margin: 20px 0 10px;">
                    <a href="{html.escape(webui_url)}" target="_blank" style="display: inline-block; background: #dc2626; color: #ffffff; text-decoration: none; padding: 12px 28px; border-radius: 8px; font-weight: 600; font-size: 15px; box-shadow: 0 2px 6px rgba(220,38,38,0.3);">
                        👉 立即前往控制台恢复监控
                    </a>
                </div>
            </div>
            <div style="padding: 16px 28px; background: #f8fafc; border-top: 1px solid #e2e8f0; text-align: center; font-size: 12px; color: #94a3b8;">
                {DEFAULT_BRAND_NAME} · 实时守护您的数据监控流水线
            </div>
        </div>
    </body>
    </html>
    """


def render_monitor_status_html(
    platform_name: str,
    check_time: str,
    status_title: str,
    status_summary: str,
    suggestion_text: str,
    metrics: Optional[List[Tuple[str, str]]] = None,
    tone: str = "info",
    webui_url: str = "http://127.0.0.1:8080",
) -> str:
    """渲染轮次提前结束 / 到时强制结束等监控状态提示邮件"""
    is_warn = tone == "warning"
    header_grad = (
        "linear-gradient(135deg, #d97706 0%, #b45309 100%)"
        if is_warn
        else "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)"
    )
    bg_outer = "#fffbeb" if is_warn else "#f0f9ff"
    border_outer = "#fde68a" if is_warn else "#bae6fd"
    tip_bg = "#fef3c7" if is_warn else "#e0f2fe"
    tip_border = "#f59e0b" if is_warn else "#0ea5e9"
    tip_color = "#92400e" if is_warn else "#075985"
    badge_text = "⏰ 爬虫轮次到时截止提醒" if is_warn else "ℹ️ 爬虫轮次提前结束提醒"

    rows_html = ""
    for k, v in (metrics or []):
        rows_html += (
            f'<tr>'
            f'<td style="padding: 8px 12px; border-bottom: 1px solid #e2e8f0; color: #64748b; width: 38%; font-size: 13px;">{html.escape(str(k))}</td>'
            f'<td style="padding: 8px 12px; border-bottom: 1px solid #e2e8f0; color: #0f172a; font-weight: 600; font-size: 13px;">{html.escape(str(v))}</td>'
            f'</tr>'
        )
    metrics_block = (
        f'<table style="width: 100%; border-collapse: collapse; margin: 16px 0; border: 1px solid #e2e8f0; border-radius: 8px; overflow: hidden;">{rows_html}</table>'
        if rows_html
        else ""
    )

    return f"""
    <!DOCTYPE html>
    <html>
    <head><meta charset="utf-8"></head>
    <body style="margin: 0; padding: 20px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: {bg_outer};">
        <div style="max-width: 650px; margin: 0 auto; background: #ffffff; border-radius: 12px; overflow: hidden; border: 1px solid {border_outer}; box-shadow: 0 4px 12px rgba(15, 23, 42, 0.08);">
            <div style="background: {header_grad}; padding: 22px 26px; color: #ffffff;">
                <div style="font-size: 13px; opacity: 0.92; margin-bottom: 4px;">{badge_text} · {html.escape(platform_name)}</div>
                <h2 style="margin: 0; font-size: 20px; font-weight: 700;">{html.escape(status_title)}</h2>
            </div>
            <div style="padding: 22px 26px;">
                <p style="font-size: 14px; color: #1e293b; line-height: 1.65; margin-top: 0;">
                    触发时间：<strong>{html.escape(check_time)}</strong><br>
                    {html.escape(status_summary)}
                </p>
                <div style="padding: 13px 16px; background: {tip_bg}; border-left: 4px solid {tip_border}; border-radius: 6px; margin: 16px 0; font-size: 14px; color: {tip_color}; line-height: 1.6;">
                    💡 <strong>优化建议</strong>：{html.escape(suggestion_text)}
                </div>
                {metrics_block}
                <div style="text-align: center; margin: 18px 0 6px;">
                    <a href="{html.escape(webui_url)}" target="_blank" style="display: inline-block; background: #0f172a; color: #ffffff; text-decoration: none; padding: 10px 24px; border-radius: 8px; font-weight: 600; font-size: 14px;">
                        前往控制台调整参数
                    </a>
                </div>
            </div>
            <div style="padding: 14px 26px; background: #f8fafc; border-top: 1px solid #e2e8f0; text-align: center; font-size: 12px; color: #94a3b8;">
                {DEFAULT_BRAND_NAME} · 爬虫任务队列与发信队列独立运行中
            </div>
        </div>
    </body>
    </html>
    """


if __name__ == "__main__":
    # 快速自测 / 演示说明
    print("=" * 60)
    print("MediaCrawler 邮件发送模块初始化就绪！")
    print("支持自动匹配的预设服务商:")
    for domain, conf in SMTP_CONFIG_MAP.items():
        print(f" - @{domain:12} => {conf['name']:14} [Host: {conf['host']}, Port: {conf['port']}]")
    print("=" * 60)
