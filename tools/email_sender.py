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
    """渲染一份美观现代的 MediaCrawler 爬取完成报告 HTML 邮件"""
    rows_html = ""
    if sample_notes:
        for idx, note in enumerate(sample_notes[:10], 1):
            title = html.escape(str(note.get("title", "无标题") or "无标题"))
            author = html.escape(str(note.get("nickname", "未知") or "未知"))
            liked = html.escape(str(note.get("liked_count", "0") or "0"))
            url = html.escape(str(note.get("note_url", "#") or "#"), quote=True)
            rows_html += f"""
            <tr style="border-bottom: 1px solid #f1f5f9;">
                <td style="padding: 10px 14px; text-align: center; color: #64748b; font-size: 13px;">{idx}</td>
                <td style="padding: 10px 14px; font-weight: 500; color: #1e293b; font-size: 14px;">
                    <a href="{url}" style="color: #2563eb; text-decoration: none;" target="_blank">{title}</a>
                </td>
                <td style="padding: 10px 14px; color: #475569; font-size: 13px;">{author}</td>
                <td style="padding: 10px 14px; text-align: center; color: #ea580c; font-weight: 600; font-size: 13px;">👍 {liked}</td>
            </tr>
            """
    else:
        rows_html = '<tr><td colspan="4" style="text-align: center; padding: 20px; color: #94a3b8;">暂无详情样本</td></tr>'

    safe_platform = html.escape(str(platform_name or "").upper())
    safe_keyword = html.escape(str(keyword or ""))
    safe_total = html.escape(str(total_count))
    safe_start = html.escape(str(start_time or ""))
    safe_end = html.escape(str(end_time or ""))

    return f"""
    <!DOCTYPE html>
    <html>
    <head><meta charset="utf-8"></head>
    <body style="margin: 0; padding: 24px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f8fafc;">
        <div style="max-width: 680px; margin: 0 auto; background: #ffffff; border-radius: 12px; box-shadow: 0 4px 12px rgba(0,0,0,0.05); overflow: hidden; border: 1px solid #e2e8f0;">
            <div style="background: linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%); padding: 24px 30px; color: #ffffff;">
                <h2 style="margin: 0; font-size: 20px; font-weight: 600;">📊 MediaCrawler 监测与爬取完成通知</h2>
                <p style="margin: 6px 0 0; opacity: 0.85; font-size: 13px;">您的社交平台采集任务已顺利执行完毕，数据汇总如下：</p>
            </div>
            
            <div style="padding: 24px 30px;">
                <table style="width: 100%; border-collapse: separate; border-spacing: 12px 0; margin-bottom: 20px;">
                    <tr>
                        <td style="background: #f8fafc; border-radius: 8px; padding: 14px; text-align: center; border: 1px solid #e2e8f0;">
                            <div style="font-size: 12px; color: #64748b;">目标平台</div>
                            <div style="font-size: 16px; font-weight: 700; color: #1e293b; margin-top: 4px;">{safe_platform}</div>
                        </td>
                        <td style="background: #f8fafc; border-radius: 8px; padding: 14px; text-align: center; border: 1px solid #e2e8f0;">
                            <div style="font-size: 12px; color: #64748b;">检索关键词</div>
                            <div style="font-size: 16px; font-weight: 700; color: #2563eb; margin-top: 4px;">{safe_keyword}</div>
                        </td>
                        <td style="background: #f8fafc; border-radius: 8px; padding: 14px; text-align: center; border: 1px solid #e2e8f0;">
                            <div style="font-size: 12px; color: #64748b;">采集总量</div>
                            <div style="font-size: 18px; font-weight: 800; color: #16a34a; margin-top: 4px;">{safe_total} 条</div>
                        </td>
                    </tr>
                </table>

                <div style="font-size: 12px; color: #64748b; margin-bottom: 16px;">
                    ⏱️ <strong>执行时间</strong>：{safe_start} ~ {safe_end}
                </div>

                <div style="margin-top: 24px;">
                    <div style="font-size: 14px; font-weight: 600; color: #1e293b; margin-bottom: 12px;">🌟 最新捕获样本预览 (Top 10)</div>
                    <table style="width: 100%; border-collapse: collapse; text-align: left; background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; overflow: hidden;">
                        <thead>
                            <tr style="background: #f1f5f9; color: #475569; font-size: 13px;">
                                <th style="padding: 10px 14px; text-align: center; width: 40px;">#</th>
                                <th style="padding: 10px 14px;">标题摘要</th>
                                <th style="padding: 10px 14px; width: 110px;">作者</th>
                                <th style="padding: 10px 14px; text-align: center; width: 70px;">互动</th>
                            </tr>
                        </thead>
                        <tbody>
                            {rows_html}
                        </tbody>
                    </table>
                </div>

                <div style="margin-top: 24px; padding: 14px; background: #eff6ff; border-radius: 8px; font-size: 13px; color: #1e40af; border-left: 4px solid #3b82f6;">
                    📎 <strong>附件提醒</strong>：完整导出表格已打包随本邮件发送，您可以直接下载附件查阅或导入 Excel / 飞书多维表格。
                </div>
            </div>

            <div style="padding: 16px 30px; background: #f8fafc; border-top: 1px solid #e2e8f0; font-size: 12px; color: #94a3b8; text-align: center;">
                本邮件由 MediaCrawler 自动调度系统发出，无需直接回复。
            </div>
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
    kw_short = _compact_email_snippet(keyword, max_len=24) or "监控任务"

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
    subject = f"{real_cnt}条UGC声音-{ordinal_str}-{kw_short}"
    stage_label = f"进行中·第{batch_num}批" if is_ongoing else "抓取完成·汇总"
    time_label = check_time or "本次巡检"

    if real_cnt > 0:
        from tools.local_ai_tagger import resolve_note_voice_comments_list

        lead_items = []
        text_lines = []
        for idx, n in enumerate(real_notes[:3], 1):
            loc_val = n.get("real_user_voice_location") or ""
            loc_tag = f"[{loc_val}]" if (ai_used_strict and loc_val) else ""
            snippet = _compact_email_snippet(n.get("title") or n.get("desc") or "无标题", max_len=22)
            lead_items.append(f"{idx}.{loc_tag}{snippet}")
            text_lines.append(f"  {idx}.{loc_tag}{snippet}")
            top_comms = resolve_note_voice_comments_list(n)[:2]
            for vc in top_comms:
                c_txt = _compact_email_snippet(vc.get("content") or "", max_len=60)
                text_lines.append(
                    f"     💬 {vc.get('username') or '客户'}（IP:{vc.get('ip_location') or '未知'} · {vc.get('time') or '未知时间'}）: {c_txt}"
                )
        leads_joined = "；".join(lead_items)
        preheader = (
            f"【真实信息 {real_cnt} 条{loc_summary}｜{stage_label}】重点关注：{leads_joined}"
            f"（共新增 {total} 条笔记，已置顶排序并附明细表）"
        )
        content_text = (
            f"【关注提醒】{time_label} 发现 {real_cnt} 条真实用户信息{loc_summary}"
            f"（{stage_label}，共新增 {total} 条笔记，关键词：{kw_short}）：\n"
            + "\n".join(text_lines)
            + "\n完整内容与 Excel 表格已随邮件附件发送，请查看详情。"
        )
    else:
        sample_items = [
            f"{i}.{_compact_email_snippet(n.get('title') or n.get('desc') or '无标题', max_len=20)}"
            for i, n in enumerate(notes[:2], 1)
        ]
        sample_joined = "；".join(sample_items) or "无"
        if ai_used_strict:
            preheader = (
                f"【AI 校验暂无真实信息｜{stage_label}】本批新增 {total} 条笔记（疑似营销 {mkt_cnt} 条），"
                f"样本：{sample_joined}"
            )
            content_text = (
                f"{DEFAULT_BRAND_NAME} 在 {time_label} 捕获 {total} 条小红书新笔记（关键词：{kw_short}，{stage_label}），"
                f"经本地 AI 校验暂未发现真实用户声音（疑似营销 {mkt_cnt} 条）。"
                f"首条样本：{sample_joined}。完整明细表格已随附件导出。"
            )
        else:
            preheader = f"【新增 {total} 条笔记｜{stage_label}】关键词“{kw_short}”速览：{sample_joined}（已附完整明细表）"
            content_text = (
                f"{DEFAULT_BRAND_NAME} 在 {time_label} 捕获到 {total} 条小红书新笔记（关键词：{kw_short}，{stage_label}），"
                f"速览：{sample_joined}。表格已随附件导出，请登录邮箱查看详情。"
            )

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
    table_rows = ""
    for idx, n in enumerate(new_notes, 1):
        title_raw = n.get("title") or "（无标题笔记）"
        desc_raw = (n.get("desc") or "").strip()
        if len(desc_raw) > 160:
            desc_raw = desc_raw[:160] + "..."
        author_raw = n.get("nickname") or "匿名用户"
        ip_loc_raw = n.get("ip_location") or "未知"
        liked_raw = str(n.get("liked_count") or "0")
        comments_cnt_raw = str(n.get("comment_count") or "0")
        url_raw = n.get("note_url") or "#"
        kw_raw = n.get("source_keyword") or keyword
        _, post_time_str = _parse_ts_ms_and_str(n.get("create_time") or n.get("time"))

        title = html.escape(str(title_raw))
        desc = html.escape(str(desc_raw))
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

        row_bg = "#ffffff" if idx % 2 == 1 else "#f8fafc"
        table_rows += f"""
        <tr style="background: {row_bg}; border-bottom: 1px solid #e2e8f0;">
            <td style="padding: 10px 6px; text-align: center; color: #64748b; font-size: 12px; font-weight: 600; vertical-align: top;">{idx}</td>
            <td style="padding: 10px 10px; vertical-align: top;">
                <div style="font-size: 13px; font-weight: 700; line-height: 1.4; margin-bottom: 5px;">
                    <a href="{url}" target="_blank" style="color: #1d4ed8; text-decoration: none;">{title}</a>
                </div>
                <div style="font-size: 11px; color: #64748b; line-height: 1.5;">
                    {quality_pill_sm}
                    <span style="display: inline-block; margin-left: 4px; color: #475569;">#{kw_label}</span>
                    <span style="display: inline-block; margin-left: 6px;">👤 {author}({ip_loc})</span>
                    {post_time_meta_td}
                    <span style="display: inline-block; margin-left: 6px; color: #ea580c;">👍 {liked} 💬 {comments_cnt}</span>
                </div>
            </td>
            {voice_td_html}
            {ins_type_td_html}
            {voice_time_td_html}
            {voice_comm_td_html}
            {ins_td_html}
            {aff_td_html}
            <td style="padding: 10px 8px; text-align: center; font-size: 12px; white-space: nowrap; vertical-align: top;">
                <a href="{url}" target="_blank" style="display: inline-block; background: #eff6ff; color: #1d4ed8; border: 1px solid #bfdbfe; padding: 3px 8px; border-radius: 4px; font-weight: 600; text-decoration: none;">查看</a>
            </td>
        </tr>
        """

        card_accent = "#10b981" if (has_voice == 1 or quality_tag == "real_user") else ("#f59e0b" if quality_tag == "peer_marketing" else "#cbd5e1")
        desc_block_html = (
            f'<div style="font-size: 13px; color: #475569; background: #f8fafc; padding: 8px 10px; border-radius: 6px; line-height: 1.55; margin-bottom: 6px;">'
            f'<span style="color: #64748b; font-size: 11px; font-weight: 600;">原帖正文摘要：</span>{desc}'
            f'</div>'
            if desc
            else ""
        )
        notes_cards += f"""
        <div style="margin-bottom: 14px; padding: 14px 16px; background: #ffffff; border: 1px solid #e2e8f0; border-left: 4px solid {card_accent}; border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,0.03);">
            <table style="width: 100%; border-collapse: collapse; margin-bottom: 8px;">
                <tr>
                    <td style="padding: 0; vertical-align: top; line-height: 1.5;">
                        <div style="margin-bottom: 4px;">{quality_badge}{voice_card_badge}{ins_type_card_badge}{ins_card_badge}{aff_card_badge}</div>
                        <div style="font-size: 15px; font-weight: 700; color: #0f172a;">
                            <a href="{url}" target="_blank" style="color: #0f172a; text-decoration: none;">{idx}. {title}</a>
                        </div>
                    </td>
                    <td style="padding: 0 0 0 10px; vertical-align: top; text-align: right; white-space: nowrap;">
                        <span style="display: inline-block; font-size: 12px; color: #ea580c; background: #fff7ed; border: 1px solid #fed7aa; padding: 3px 8px; border-radius: 4px; font-weight: 600;">
                            👍 {liked} · 💬 {comments_cnt}
                        </span>
                    </td>
                </tr>
            </table>
            <div style="font-size: 12px; color: #64748b; margin-bottom: 8px; line-height: 1.5;">
                👤 博主: <strong style="color: #334155;">{author}</strong> ({ip_loc}) &nbsp;·&nbsp; 🏷️ #{kw_label} &nbsp;·&nbsp; 📅 原帖发布: {post_time_meta_card}
            </div>
            {voice_time_card_html}
            {voice_comm_card_html}
            {desc_block_html}
            {ai_reason_html}
            {ins_reason_html}
            {aff_reason_html}
            <div style="margin-top: 8px; text-align: right;">
                <a href="{url}" target="_blank" style="color: #2563eb; text-decoration: none; font-weight: 600; font-size: 12px;">打开笔记原文 ➔</a>
            </div>
        </div>
        """

    if is_ongoing:
        header_gradient = "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)"
        sub_title = f"⏳ 任务进行中 · 第 {batch_num} 批分段提前送达"
        status_banner = f"""
        <div style="margin: 0 24px 14px; padding: 11px 15px; background: #f0f9ff; border-left: 4px solid #0284c7; border-radius: 6px; font-size: 13px; color: #0369a1; line-height: 1.5;">
            📢 <strong>分段提前推送提醒</strong>：当前小红书抓取任务仍在后台稳步进行中。为保障最新信息的时效性，系统已按照预定时间窗口，准时为您提前派送本批次捕获的 <strong>{len(new_notes)}</strong> 条新帖；剩余尚未爬取的内容将在后续周期持续送达。
        </div>
        """
    else:
        header_gradient = "linear-gradient(135deg, #059669 0%, #047857 100%)"
        sub_title = "✅ 阶段全部完成 · 最终汇总速报"
        status_banner = f"""
        <div style="margin: 0 24px 14px; padding: 11px 15px; background: #f0fdf4; border-left: 4px solid #16a34a; border-radius: 6px; font-size: 13px; color: #166534; line-height: 1.5;">
            🎉 <strong>阶段抓取完成</strong>：本次爬虫巡检已全部执行完毕，本批共汇总 <strong>{len(new_notes)}</strong> 条增量新帖。
        </div>
        """

    has_excel_voice_times = (
        any(bool(((n or {}).get("real_user_voice_times") or "").strip()) for n in (new_notes or []))
        and any(bool(t) for t in resolved_voice_times)
    )
    has_excel_voice_comms = any(bool(vc) for vc in resolved_voice_comments)
    has_excel_insurance_type = bool(use_insurance_type_col)
    excel_col_cnt = (
        22
        + (2 if use_ai_col else 0)
        + (2 if use_insurance_col else 0)
        + (1 if has_excel_voice_times else 0)
        + (1 if has_excel_voice_comms else 0)
        + (1 if has_excel_insurance_type else 0)
        + (2 if use_affluence_col else 0)
    )
    attachment_banner = ""
    if attachment_filename:
        safe_fname = html.escape(str(attachment_filename))
        attachment_banner = f"""
        <div style="margin: 0 24px 14px; padding: 11px 15px; background: #eff6ff; border-left: 4px solid #3b82f6; border-radius: 6px; font-size: 13px; color: #1e40af; line-height: 1.5;">
            📎 <strong>自动导出表格附件</strong>：本批完整 {excel_col_cnt} 列 Excel 表格（<strong>{safe_fname}</strong>，含正文、真实客户评论、发布时间、判定依据与链接）已随本邮件作为附件发送，请查收下载。
        </div>
        """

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

    real_voice_banner = ""
    if summary_stats["real_cnt"] > 0:
        real_voice_banner = f"""
        <div style="margin: 0 24px 14px; padding: 11px 15px; background: #ecfdf5; border: 1px solid #a7f3d0; border-left: 4px solid #059669; border-radius: 6px; font-size: 13px; color: #065f46; line-height: 1.55;">
            🎯 <strong>重点线索关注</strong>：本批发现 <strong>{summary_stats["real_cnt"]}</strong> 条真实用户信息{html.escape(summary_stats["loc_summary"])}，已自动置顶排在最前，请优先查看！
        </div>
        """
    elif summary_stats["ai_used_strict"]:
        real_voice_banner = f"""
        <div style="margin: 0 24px 14px; padding: 11px 15px; background: #fffbeb; border: 1px solid #fde68a; border-left: 4px solid #d97706; border-radius: 6px; font-size: 13px; color: #92400e; line-height: 1.55;">
            📢 <strong>AI 预筛结果</strong>：本批 {summary_stats["total"]} 条新帖经本地模型逐条校验，暂未发现真实用户声音（其中疑似营销 {summary_stats["mkt_cnt"]} 条）。
        </div>
        """

    voice_th_html = '<th style="padding: 10px 8px; text-align: center; width: 102px; white-space: nowrap;">是否含有真实用户声音</th>' if use_ai_col else ""
    ins_type_th_html = '<th style="padding: 10px 8px; text-align: center; width: 96px; white-space: nowrap;">保险类型</th>' if use_insurance_type_col else ""
    voice_time_th_html = '<th style="padding: 10px 8px; width: 168px; white-space: nowrap;">真实客户发声时间</th>' if use_voice_time_col else ""
    voice_comm_th_html = '<th style="padding: 10px 8px; width: 255px; white-space: nowrap;">真实客户评论内容</th>' if use_voice_comments_col else ""
    ins_th_html = '<th style="padding: 10px 8px; text-align: center; width: 96px; white-space: nowrap;">博主是否保险销售</th>' if use_insurance_col else ""
    aff_th_html = '<th style="padding: 10px 8px; text-align: center; width: 92px; white-space: nowrap;">消费潜力</th>' if use_affluence_col else ""
    summary_table_html = f"""
    <div style="margin: 0 24px 20px;">
        <div style="font-size: 14px; font-weight: 700; color: #1e293b; margin-bottom: 10px;">📊 本批新帖汇总一览表（共 {len(new_notes)} 条{' · 已按真实用户声音与时效优先排序' if (use_ai_col or use_insurance_col) else ''}）</div>
        <div style="overflow-x: auto; -webkit-overflow-scrolling: touch; border: 1px solid #cbd5e1; border-radius: 8px;">
            <table style="width: 100%; border-collapse: collapse; text-align: left; background: #ffffff;">
                <thead>
                    <tr style="background: #1e293b; color: #ffffff; font-size: 12px;">
                        <th style="padding: 10px 6px; text-align: center; width: 34px; white-space: nowrap;">#</th>
                        <th style="padding: 10px 10px; min-width: 210px;">笔记标题 / 博主 / 标签</th>
                        {voice_th_html}
                        {ins_type_th_html}
                        {voice_time_th_html}
                        {voice_comm_th_html}
                        {ins_th_html}
                        {aff_th_html}
                        <th style="padding: 10px 8px; text-align: center; width: 54px; white-space: nowrap;">详情</th>
                    </tr>
                </thead>
                <tbody>
                    {table_rows}
                </tbody>
            </table>
        </div>
    </div>
    """

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <style>
            @media only screen and (max-width: 680px) {{
                .mc-wrap {{ padding: 8px !important; }}
                .mc-card-pad {{ padding-left: 12px !important; padding-right: 12px !important; }}
            }}
        </style>
    </head>
    <body class="mc-wrap" style="margin: 0; padding: 18px; font-family: -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f1f5f9;">
        {preheader_html}
        <div style="max-width: 980px; width: 100%; margin: 0 auto; background: #ffffff; border-radius: 12px; overflow: hidden; border: 1px solid #e2e8f0; box-shadow: 0 4px 14px rgba(15,23,42,0.06);">
            <div style="background: {header_gradient}; padding: 20px 24px; color: #ffffff;">
                <div style="font-size: 13px; opacity: 0.92; margin-bottom: 4px;">📡 {DEFAULT_BRAND_NAME} ({sub_title})</div>
                <h2 style="margin: 0; font-size: 20px; font-weight: 700; line-height: 1.35;">发现 {len(new_notes)} 条与“{html.escape(str(keyword))}”相关的最新笔记！</h2>
            </div>
            <div class="mc-card-pad" style="padding: 14px 24px; background: #f8fafc; border-bottom: 1px solid #e2e8f0; font-size: 13px; color: #64748b; margin-bottom: 14px;">
                🎯 监控平台: <strong>{html.escape(platform_name.upper())}</strong> &nbsp;|&nbsp; ⏱️ 巡检时间: <strong>{html.escape(str(check_time))}</strong>
            </div>
            {real_voice_banner}
            {status_banner}
            {attachment_banner}
            {summary_table_html}
            <div class="mc-card-pad" style="padding: 0 24px 20px; background: #ffffff;">
                <div style="font-size: 14px; font-weight: 700; color: #1e293b; margin-bottom: 12px;">📝 详细内容与真实客户评论卡片</div>
                {notes_cards}
            </div>
            <div style="padding: 16px 24px; background: #f8fafc; border-top: 1px solid #e2e8f0; text-align: center; font-size: 12px; color: #94a3b8;">
                {DEFAULT_BRAND_NAME} · 24小时自动化监控服务
            </div>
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
