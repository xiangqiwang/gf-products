# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/config/base_config.py
# GitHub: https://github.com/NanmiCoder
# Licensed under NON-COMMERCIAL LEARNING LICENSE 1.1
#

# 声明：本代码仅供学习和研究目的使用。使用者应遵守以下原则：
# 1. 不得用于任何商业用途。
# 2. 使用时应遵守目标平台的使用条款和robots.txt规则。
# 3. 不得进行大规模爬取或对平台造成运营干扰。
# 4. 应合理控制请求频率，避免给目标平台带来不必要的负担。
# 5. 不得用于任何非法或不当的用途。
#
# 详细许可条款请参阅项目根目录下的LICENSE文件。
# 使用本代码即表示您同意遵守上述原则和LICENSE中的所有条款。

# Basic configuration
PLATFORM = "xhs"  # Platform, xhs | dy | ks | bili | wb | tieba | zhihu

# 是否使用海外版小红书 (rednote.com)
# 开启后 API 走 webapi.rednote.com，cookie 域使用 .rednote.com
XHS_INTERNATIONAL = False

KEYWORDS = "车险,意外险,健康险,医疗险,宠物保险,想买保险,求推荐保险"  # Keyword search configuration, separated by English commas
LOGIN_TYPE = "qrcode"  # qrcode or phone or cookie
COOKIES = ""
CRAWLER_TYPE = (
    "search"  # Crawling type, search (keyword search) | detail (post details) | creator (creator homepage data)
)
# Whether to enable IP proxy
ENABLE_IP_PROXY = False

# Number of proxy IP pools
IP_PROXY_POOL_COUNT = 2

# Proxy IP provider name
IP_PROXY_PROVIDER_NAME = "kuaidaili"  # kuaidaili | wandouhttp

# Setting to True will not open the browser (headless browser)
# Setting False will open a browser
# If Xiaohongshu keeps scanning the code to log in but fails, open the browser and manually pass the sliding verification code.
# If Douyin keeps prompting failure, open the browser and see if mobile phone number verification appears after scanning the QR code to log in. If it does, manually go through it and try again.
HEADLESS = False

# Whether to save login status
SAVE_LOGIN_STATE = True

# ==================== CDP (Chrome DevTools Protocol) 配置 ====================
# 是否启用 CDP 模式 - 使用用户本地的 Chrome/Edge 浏览器进行爬取，具有更好的反检测能力
# 开启后，会自动检测并启动用户的 Chrome/Edge 浏览器，通过 CDP 协议进行控制
# 该方式使用真实浏览器环境，包括用户的扩展、Cookie 和设置，大幅降低被风控检测的风险
ENABLE_CDP_MODE = True

# CDP 调试端口，用于与浏览器通信
# 如果端口被占用，系统会自动尝试下一个可用端口
CDP_DEBUG_PORT = 9223

# 自定义浏览器路径（可选）
# 如果为空，系统会自动检测 Chrome/Edge 的安装路径
# Windows 示例: "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
# macOS 示例: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CUSTOM_BROWSER_PATH = ""

# 是否在 CDP 模式下启用无头模式
# 注意：即使设置为 True，某些反检测功能在无头模式下可能无法正常工作
CDP_HEADLESS = False

# 浏览器启动超时时间（秒）
BROWSER_LAUNCH_TIMEOUT = 60

# 是否连接用户已打开的浏览器，而不是启动新的浏览器
# 开启后，程序会连接一个已经启用了远程调试的浏览器
# 用户需要在 Chrome 中开启远程调试：chrome://inspect/#remote-debugging
# 或者使用命令行参数启动 Chrome：--remote-debugging-port=9222
# 这种方式反检测效果最好，因为直接使用用户真实浏览器的所有 Cookie、扩展和浏览历史
CDP_CONNECT_EXISTING = True

# 程序结束时是否自动关闭浏览器
# 设置为 False 可以保持浏览器运行，方便调试
AUTO_CLOSE_BROWSER = True

# Data saving type option configuration, supports: csv, db, json, jsonl, sqlite, excel, postgres. It is best to save to DB, with deduplication function.
SAVE_DATA_OPTION = "sqlite"  # csv or db or json or jsonl or sqlite or excel or postgres

# Data saving path, if not specified by default, it will be saved to the data folder.
SAVE_DATA_PATH = ""

# Browser file configuration cached by the user's browser
USER_DATA_DIR = "%s_user_data_dir"  # %s will be replaced by platform name

# The number of pages to start crawling starts from the first page by default
START_PAGE = 1

# Control the number of crawled videos/posts
CRAWLER_MAX_NOTES_COUNT = 15

# Date range filtering for posts (Format: YYYY-MM-DD)
START_DATE = ""
END_DATE = ""

# Maximum text length limit (0 means no limit, >0 means max allowed characters)
MAX_TEXT_LENGTH = 50

# Main mandatory keyword (must contain in visible text, empty means no restriction)
MAIN_MANDATORY_KEYWORD = ""

# Prohibited/Exclude keywords (must not contain in title, content, or nickname; multiple keywords separated by commas)
EXCLUDE_KEYWORDS = ""
EXCLUDE_KEYWORD = ""

# Transparent rule-based filter settings (No AI / Zero Token)
ENABLE_PEER_FILTER = True
PEER_FILTER_ACTION = "tag"  # "tag" (save to DB with quality tag) or "drop" (discard)
REAL_USER_KEYWORDS = "广告勿扰, 推销勿来, 广告勿来, 拒绝推销, 中介勿扰, 业务员勿扰, 广告勿进, 求推荐, 真诚发问, 帮忙看看, 大家看看, 纠结, 现身说法, 说下感受, 正颌手术, 肠胃镜, 拼团还差人, 有人拼"
PEER_AUTHOR_KEYWORDS = "保险, 规划, 顾问, 经纪, 诊所, 学堂, 带病体, 团队, 产险, 寿险, 代理, 说保, 话保, 话bx, 财富管理, 大童, 小雨伞, 银保众联, 众安尊享, PA, ℡, 微信号"
PEER_TITLE_KEYWORDS = "全网最细, 一张图, 一图, 保姆级, 最全, 避坑, 深度解读, 深度解析, 横向对比, 盘点, 别乱买, 建议等等, 幸亏没买, 后背一凉, 办卡送, 送宠物险, 送险, 福瑞版, 她享保, 好孕安康, 慢病百万医"
PEER_TEXT_KEYWORDS = "评论区留言办卡, 私信我, 找我, 滴滴我, 快来联系, 出单, 家庭单多人多折, 除五类严重既往症, 万内赔付, 保险行业信息差, 保险同业, 做父母的，求的就是一份踏实安心, 趁早规划.*被拒保, 清凉一夏平安伴, 贵州学平险, 免健告百万医疗, 股份有限公司承保, 发行驶证给我, 免费给你核算报价, 免费核算报价"
PEER_EMOJI_THRESHOLD = 3
PEER_MARKETING_EMOJIS = "🏡,🏥,🔟,👨‍👩‍👧‍👦,👑,👶,🫄,💡,💰,🔸,☀️,🤔,☂️,🛡️,💊"

# Current task ID (0 means untracked or manual run)
CURRENT_TASK_ID = 0
TASK_ID = 0
MONITOR_MODE = False
# 采集链路来源标记：monitor / collection / topic。监控只把自己采的数据纳入发信候选。
COLLECT_SOURCE = "collection"
ENABLE_INSURANCE_SALES_CHECK = False
# 每轮最多为「规则已判营销」的笔记补抓多少个作者主页做保险销售核查（0 表示不补抓）。
# 这类笔记原本会跳过主页请求以降低风控，但会导致作者长期停在「未核查」，故按预算逐步补齐。
CREATOR_BACKFILL_MAX_PER_ROUND = 30

# 融合搜索：关键词搜索之外，再按昵称匹配同名作者，并补采其近期作品
# （用户需求：搜「红旗」既能拿到含红旗的笔记，也能拿到昵称叫红旗/一汽红旗的博主作品）
ENABLE_AUTHOR_FUSION = False
# 每个关键词最多融合几位作者 + 每位作者最多补采几篇（控制请求量与风控）
AUTHOR_FUSION_MAX_CREATORS = 2
AUTHOR_FUSION_NOTES_PER_CREATOR = 5

# Search sorting mode (latest | general | popular)
SEARCH_SORT_TYPE = "latest"

# Controlling the number of concurrent crawlers
MAX_CONCURRENCY_NUM = 1

# Whether to enable crawling media mode (including image or video resources), crawling media is not enabled by default
ENABLE_GET_MEIDAS = False

# Whether to enable comment crawling mode. Comment crawling is enabled by default.
ENABLE_GET_COMMENTS = True

# Control the number of crawled first-level comments (single video/post)
CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES = 10

# Whether to enable the mode of crawling second-level comments. By default, crawling of second-level comments is not enabled.
# If the old version of the project uses db, you need to refer to schema/tables.sql line 287 to add table fields.
ENABLE_GET_SUB_COMMENTS = False

# word cloud related
# Whether to enable generating comment word clouds
ENABLE_GET_WORDCLOUD = False
# Custom words and their groups
# Add rule: xx:yy where xx is a custom-added phrase, and yy is the group name to which the phrase xx is assigned.
CUSTOM_WORDS = {
    "零几": "年份",  # Recognize "zero points" as a whole
    "高频词": "专业术语",  # Example custom words
}

# Deactivate (disabled) word file path
STOP_WORDS_FILE = "./docs/hit_stopwords.txt"

# Chinese font file path
FONT_PATH = "./docs/STZHONGS.TTF"

# Crawl interval (拟人化随机延迟区间，单位：秒)
CRAWLER_MAX_SLEEP_SEC = 8
CRAWLER_SLEEP_SEC_MIN = 6
CRAWLER_SLEEP_SEC_MAX = 12

# 是否禁用 SSL 证书验证。仅在使用企业代理、Burp Suite、mitmproxy 等会注入自签名证书的中间人代理时设为 True。
# 警告：禁用 SSL 验证将使所有流量暴露于中间人攻击风险，请勿在生产环境中开启。
DISABLE_SSL_VERIFY = False

from .bilibili_config import *
from .xhs_config import *
from .dy_config import *
from .ks_config import *
from .weibo_config import *
from .tieba_config import *
from .zhihu_config import *
