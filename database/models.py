# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/database/models.py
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

from sqlalchemy import create_engine, Column, Integer, Text, String, BigInteger, DateTime
import datetime
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

Base = declarative_base()

class BilibiliVideo(Base):
    __tablename__ = 'bilibili_video'
    id = Column(Integer, primary_key=True, comment='主键ID')
    video_id = Column(BigInteger, nullable=False, index=True, unique=True, comment='视频ID')
    video_url = Column(Text, nullable=False, comment='视频URL')
    user_id = Column(BigInteger, index=True, comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    liked_count = Column(Integer, comment='点赞数')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    video_type = Column(Text, comment='视频类型')
    title = Column(Text, comment='视频标题')
    desc = Column(Text, comment='视频描述')
    create_time = Column(BigInteger, index=True, comment='创建时间戳')
    disliked_count = Column(Text, comment='点踩数')
    video_play_count = Column(Text, comment='播放数')
    video_favorite_count = Column(Text, comment='收藏数')
    video_share_count = Column(Text, comment='分享数')
    video_coin_count = Column(Text, comment='硬币数')
    video_danmaku = Column(Text, comment='弹幕数')
    video_comment = Column(Text, comment='评论数')
    video_cover_url = Column(Text, comment='视频封面URL')
    source_keyword = Column(Text, default='', comment='来源关键词')

class BilibiliVideoComment(Base):
    __tablename__ = 'bilibili_video_comment'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(255), comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    sex = Column(Text, comment='性别')
    sign = Column(Text, comment='签名')
    avatar = Column(Text, comment='头像')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    comment_id = Column(BigInteger, index=True, comment='评论ID')
    video_id = Column(BigInteger, index=True, comment='视频ID')
    content = Column(Text, comment='评论内容')
    create_time = Column(BigInteger, comment='创建时间戳')
    sub_comment_count = Column(Text, comment='子评论数')
    parent_comment_id = Column(String(255), comment='父评论ID')
    like_count = Column(Text, default='0', comment='点赞数')

class BilibiliUpInfo(Base):
    __tablename__ = 'bilibili_up_info'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(BigInteger, index=True, comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    sex = Column(Text, comment='性别')
    sign = Column(Text, comment='签名')
    avatar = Column(Text, comment='头像')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    total_fans = Column(Integer, comment='总粉丝数')
    total_liked = Column(Integer, comment='总获赞数')
    user_rank = Column(Integer, comment='用户等级')
    is_official = Column(Integer, comment='是否官方认证')

class BilibiliContactInfo(Base):
    __tablename__ = 'bilibili_contact_info'
    id = Column(Integer, primary_key=True, comment='主键ID')
    up_id = Column(BigInteger, index=True, comment='UP主ID')
    fan_id = Column(BigInteger, index=True, comment='粉丝ID')
    up_name = Column(Text, comment='UP主名称')
    fan_name = Column(Text, comment='粉丝名称')
    up_sign = Column(Text, comment='UP主签名')
    fan_sign = Column(Text, comment='粉丝签名')
    up_avatar = Column(Text, comment='UP主头像')
    fan_avatar = Column(Text, comment='粉丝头像')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')

class BilibiliUpDynamic(Base):
    __tablename__ = 'bilibili_up_dynamic'
    id = Column(Integer, primary_key=True, comment='主键ID')
    dynamic_id = Column(BigInteger, index=True, comment='动态ID')
    user_id = Column(String(255), comment='用户ID')
    user_name = Column(Text, comment='用户名称')
    text = Column(Text, comment='动态内容')
    type = Column(Text, comment='动态类型')
    pub_ts = Column(BigInteger, comment='发布时间戳')
    total_comments = Column(Integer, comment='总评论数')
    total_forwards = Column(Integer, comment='总转发数')
    total_liked = Column(Integer, comment='总点赞数')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')

class DouyinAweme(Base):
    __tablename__ = 'douyin_aweme'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(255), comment='用户ID')
    sec_uid = Column(String(255), comment='安全用户ID')
    short_user_id = Column(String(255), comment='短用户ID')
    user_unique_id = Column(String(255), comment='用户唯一ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    user_signature = Column(Text, comment='用户签名')
    ip_location = Column(Text, comment='IP地址位置')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    aweme_id = Column(BigInteger, index=True, comment='作品ID')
    aweme_type = Column(Text, comment='作品类型')
    title = Column(Text, comment='作品标题')
    desc = Column(Text, comment='作品描述')
    create_time = Column(BigInteger, index=True, comment='创建时间戳')
    liked_count = Column(Text, comment='点赞数')
    comment_count = Column(Text, comment='评论数')
    share_count = Column(Text, comment='分享数')
    collected_count = Column(Text, comment='收藏数')
    aweme_url = Column(Text, comment='作品URL')
    cover_url = Column(Text, comment='封面URL')
    video_download_url = Column(Text, comment='视频下载URL')
    music_download_url = Column(Text, comment='音乐下载URL')
    note_download_url = Column(Text, comment='笔记下载URL')
    source_keyword = Column(Text, default='', comment='来源关键词')

class DouyinAwemeComment(Base):
    __tablename__ = 'douyin_aweme_comment'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(255), comment='用户ID')
    sec_uid = Column(String(255), comment='安全用户ID')
    short_user_id = Column(String(255), comment='短用户ID')
    user_unique_id = Column(String(255), comment='用户唯一ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    user_signature = Column(Text, comment='用户签名')
    ip_location = Column(Text, comment='IP地址位置')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    comment_id = Column(BigInteger, index=True, comment='评论ID')
    aweme_id = Column(BigInteger, index=True, comment='作品ID')
    content = Column(Text, comment='评论内容')
    create_time = Column(BigInteger, comment='创建时间戳')
    sub_comment_count = Column(Text, comment='子评论数')
    parent_comment_id = Column(String(255), comment='父评论ID')
    like_count = Column(Text, default='0', comment='点赞数')
    pictures = Column(Text, default='', comment='图片')

class DyCreator(Base):
    __tablename__ = 'dy_creator'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(255), comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    ip_location = Column(Text, comment='IP地址位置')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    desc = Column(Text, comment='描述')
    gender = Column(Text, comment='性别')
    follows = Column(Text, comment='关注数')
    fans = Column(Text, comment='粉丝数')
    interaction = Column(Text, comment='互动数')
    videos_count = Column(String(255), comment='视频数量')

class KuaishouVideo(Base):
    __tablename__ = 'kuaishou_video'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(64), comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    video_id = Column(String(255), index=True, comment='视频ID')
    video_type = Column(Text, comment='视频类型')
    title = Column(Text, comment='视频标题')
    desc = Column(Text, comment='视频描述')
    create_time = Column(BigInteger, index=True, comment='创建时间戳')
    liked_count = Column(Text, comment='点赞数')
    viewd_count = Column(Text, comment='观看数')
    video_url = Column(Text, comment='视频URL')
    video_cover_url = Column(Text, comment='视频封面URL')
    video_play_url = Column(Text, comment='视频播放URL')
    source_keyword = Column(Text, default='', comment='来源关键词')

class KuaishouVideoComment(Base):
    __tablename__ = 'kuaishou_video_comment'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(Text, comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    comment_id = Column(BigInteger, index=True, comment='评论ID')
    video_id = Column(String(255), index=True, comment='视频ID')
    content = Column(Text, comment='评论内容')
    create_time = Column(BigInteger, comment='创建时间戳')
    sub_comment_count = Column(Text, comment='子评论数')

class WeiboNote(Base):
    __tablename__ = 'weibo_note'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(255), comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    gender = Column(Text, comment='性别')
    profile_url = Column(Text, comment='个人主页URL')
    ip_location = Column(Text, default='', comment='IP地址位置')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    note_id = Column(BigInteger, index=True, comment='笔记ID')
    content = Column(Text, comment='笔记内容')
    create_time = Column(BigInteger, index=True, comment='创建时间戳')
    create_date_time = Column(String(255), index=True, comment='创建日期时间')
    liked_count = Column(Text, comment='点赞数')
    comments_count = Column(Text, comment='评论数')
    shared_count = Column(Text, comment='分享数')
    note_url = Column(Text, comment='笔记URL')
    source_keyword = Column(Text, default='', comment='来源关键词')
    user_fans_count = Column(Text, default='0', comment='作者粉丝数')

class WeiboNoteComment(Base):
    __tablename__ = 'weibo_note_comment'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(255), comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    gender = Column(Text, comment='性别')
    profile_url = Column(Text, comment='个人主页URL')
    ip_location = Column(Text, default='', comment='IP地址位置')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    comment_id = Column(BigInteger, index=True, comment='评论ID')
    note_id = Column(BigInteger, index=True, comment='笔记ID')
    content = Column(Text, comment='评论内容')
    create_time = Column(BigInteger, comment='创建时间戳')
    create_date_time = Column(String(255), index=True, comment='创建日期时间')
    comment_like_count = Column(Text, comment='评论点赞数')
    sub_comment_count = Column(Text, comment='子评论数')
    parent_comment_id = Column(String(255), comment='父评论ID')

class WeiboCreator(Base):
    __tablename__ = 'weibo_creator'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(255), comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    ip_location = Column(Text, comment='IP地址位置')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    desc = Column(Text, comment='描述')
    gender = Column(Text, comment='性别')
    follows = Column(Text, comment='关注数')
    fans = Column(Text, comment='粉丝数')
    tag_list = Column(Text, comment='标签列表')

class XhsCreator(Base):
    __tablename__ = 'xhs_creator'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(255), comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    ip_location = Column(Text, comment='IP地址位置')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    desc = Column(Text, comment='描述')
    gender = Column(Text, comment='性别')
    follows = Column(Text, comment='关注数')
    fans = Column(Text, comment='粉丝数')
    interaction = Column(Text, comment='互动数')
    tag_list = Column(Text, comment='标签列表')
    is_insurance_sales = Column(Integer, default=-1, comment='是否保险销售: -1未检测, 0否, 1是')
    insurance_sales_reason = Column(Text, default='', comment='保险销售判定依据')
    insurance_sales_source = Column(String(32), default='', comment='判定来源: rule_profile, rule_homepage_clean, ai_homepage')
    insurance_checked_ts = Column(BigInteger, default=0, comment='保险销售核查时间戳')
    recent_note_titles = Column(Text, default='', comment='最近作品标题JSON')
    affluence_score = Column(Integer, default=-1, comment='消费潜力分数: -1未评估, 0-100(宁漏不误的保守评分)')
    affluence_reason = Column(Text, default='', comment='消费潜力判定依据')
    affluence_source = Column(String(32), default='', comment='消费潜力判定来源: ai_homepage, ai_comment_only')
    affluence_checked_ts = Column(BigInteger, default=0, comment='消费潜力评估时间戳')

class MonitorReviewNote(Base):
    """门控误伤复核池：作者被判销售、但标题/正文含强求购信号的笔记。"""
    __tablename__ = 'monitor_review_note'
    id = Column(Integer, primary_key=True, comment='主键ID')
    note_id = Column(String(255), unique=True, index=True, comment='笔记ID')
    user_id = Column(String(255), default='', comment='作者ID')
    nickname = Column(Text, default='', comment='作者昵称')
    title = Column(Text, default='', comment='笔记标题')
    desc = Column(Text, default='', comment='笔记正文摘要')
    source_keyword = Column(Text, default='', comment='来源关键词')
    buyer_signal = Column(String(64), default='', comment='命中的强求购信号词')
    author_reason = Column(Text, default='', comment='作者判销售依据')
    status = Column(String(16), default='pending', index=True, comment='复核状态: pending/approved/rejected')
    review_note = Column(Text, default='', comment='复核备注')
    detected_ts = Column(BigInteger, default=0, comment='进入复核池时间戳')
    reviewed_ts = Column(BigInteger, default=0, comment='复核时间戳')

class XhsNote(Base):
    __tablename__ = 'xhs_note'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(255), comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    ip_location = Column(Text, comment='IP地址位置')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    note_id = Column(String(255), index=True, comment='笔记ID')
    type = Column(Text, comment='笔记类型')
    title = Column(Text, comment='笔记标题')
    desc = Column(Text, comment='笔记描述')
    video_url = Column(Text, comment='视频URL')
    time = Column(BigInteger, index=True, comment='时间戳')
    last_update_time = Column(BigInteger, comment='最后更新时间戳')
    liked_count = Column(Text, comment='点赞数')
    collected_count = Column(Text, comment='收藏数')
    comment_count = Column(Text, comment='评论数')
    share_count = Column(Text, comment='分享数')
    image_list = Column(Text, comment='图片列表')
    tag_list = Column(Text, comment='标签列表')
    note_url = Column(Text, comment='笔记URL')
    source_keyword = Column(Text, default='', comment='来源关键词')
    user_fans_count = Column(Text, default='0', comment='作者粉丝数')
    xsec_token = Column(Text, default='', comment='xsec_token')
    comments = Column(Text, default='', comment='评论列表文本')
    quality_tag = Column(String(32), default='normal', comment='质量标注: real_user, peer_marketing, normal')
    quality_reason = Column(Text, default='', comment='质量判定原因')
    ai_is_marketing = Column(Integer, default=-1, comment='AI营销校验: -1未校验, 0非营销, 1营销内容')
    has_real_user_voice = Column(Integer, default=-1, comment='AI真实用户声音: -1未校验, 0否, 1是')
    real_user_voice_location = Column(String(32), default='', comment='真实用户声音位置: 帖子, 评论区, 帖子和评论区, 无')
    real_user_voice_times = Column(Text, default='', comment='真实客户发声时间明细(按时间倒序多行)')
    real_user_voice_comments = Column(Text, default='', comment='真实客户评论明细JSON(含username/ip_location/time/content)')
    ai_tag_reason = Column(Text, default='', comment='AI清洗判定依据')
    ai_model = Column(String(64), default='', comment='AI打标模型名称')
    ai_tagged_ts = Column(BigInteger, default=0, comment='AI打标时间戳')
    creator_is_insurance_sales = Column(Integer, default=-1, comment='博主是否保险销售: -1未核查, 0否, 1是')
    creator_insurance_reason = Column(Text, default='', comment='博主保险销售判定依据')
    insurance_type = Column(String(64), default='', comment='AI识别保险类型: 健康险, 意外险, 医疗险, 寿险, 投资保险, 宠物险, 财产险, 车险')
    affluence_score = Column(Integer, default=-1, comment='作者消费潜力分数: -1未评估, 0-100(宁漏不误的保守评分)')
    affluence_reason = Column(Text, default='', comment='作者消费潜力判定依据')
    is_pushed = Column(Integer, default=0, index=True, comment='是否已邮件推送')
    collect_source = Column(String(16), default='', index=True, comment='数据来源: monitor/collection/topic（监控只推 monitor 来源）')

class XhsNoteMetaCache(Base):
    __tablename__ = 'xhs_note_meta_cache'
    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    note_id = Column(String(255), nullable=False, unique=True, comment='笔记ID')
    post_time_ms = Column(BigInteger, nullable=False, default=0, comment='发帖时间戳(毫秒)')
    post_date = Column(String(16), nullable=False, default='', index=True, comment='发帖日期(YYYY-MM-DD)')
    source_keyword = Column(Text, default='', comment='首次缓存时的搜索关键词')
    updated_ts = Column(BigInteger, nullable=False, default=0, index=True, comment='缓存更新时间戳')

class XhsNoteComment(Base):
    __tablename__ = 'xhs_note_comment'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(255), comment='用户ID')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    ip_location = Column(Text, comment='IP地址位置')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    comment_id = Column(String(255), index=True, comment='评论ID')
    create_time = Column(BigInteger, index=True, comment='创建时间戳')
    note_id = Column(String(255), comment='笔记ID')
    content = Column(Text, comment='评论内容')
    sub_comment_count = Column(Integer, comment='子评论数')
    pictures = Column(Text, comment='图片')
    parent_comment_id = Column(String(255), comment='父评论ID')
    like_count = Column(Text, comment='点赞数')
    affluence_score = Column(Integer, default=-1, comment='评论者消费潜力分数: -1未评估, 0-100(宁漏不误的保守评分)')
    affluence_reason = Column(Text, default='', comment='评论者消费潜力判定依据')

class TiebaNote(Base):
    __tablename__ = 'tieba_note'
    id = Column(Integer, primary_key=True, comment='主键ID')
    note_id = Column(String(644), index=True, comment='笔记ID')
    title = Column(Text, comment='笔记标题')
    desc = Column(Text, comment='笔记描述')
    note_url = Column(Text, comment='笔记URL')
    publish_time = Column(String(255), index=True, comment='发布时间')
    user_link = Column(Text, default='', comment='用户链接')
    user_nickname = Column(Text, default='', comment='用户昵称')
    user_avatar = Column(Text, default='', comment='用户头像')
    tieba_id = Column(String(255), default='', comment='贴吧ID')
    tieba_name = Column(Text, comment='贴吧名称')
    tieba_link = Column(Text, comment='贴吧链接')
    total_replay_num = Column(Integer, default=0, comment='总回复数')
    total_replay_page = Column(Integer, default=0, comment='总回复页数')
    ip_location = Column(Text, default='', comment='IP地址位置')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    source_keyword = Column(Text, default='', comment='来源关键词')

class TiebaComment(Base):
    __tablename__ = 'tieba_comment'
    id = Column(Integer, primary_key=True, comment='主键ID')
    comment_id = Column(String(255), index=True, comment='评论ID')
    parent_comment_id = Column(String(255), default='', comment='父评论ID')
    content = Column(Text, comment='评论内容')
    user_link = Column(Text, default='', comment='用户链接')
    user_nickname = Column(Text, default='', comment='用户昵称')
    user_avatar = Column(Text, default='', comment='用户头像')
    tieba_id = Column(String(255), default='', comment='贴吧ID')
    tieba_name = Column(Text, comment='贴吧名称')
    tieba_link = Column(Text, comment='贴吧链接')
    publish_time = Column(String(255), index=True, comment='发布时间')
    ip_location = Column(Text, default='', comment='IP地址位置')
    sub_comment_count = Column(Integer, default=0, comment='子评论数')
    note_id = Column(String(255), index=True, comment='笔记ID')
    note_url = Column(Text, comment='笔记URL')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')

class TiebaCreator(Base):
    __tablename__ = 'tieba_creator'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(64), comment='用户ID')
    user_name = Column(Text, comment='用户名')
    nickname = Column(Text, comment='用户昵称')
    avatar = Column(Text, comment='用户头像')
    ip_location = Column(Text, comment='IP地址位置')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')
    gender = Column(Text, comment='性别')
    follows = Column(Text, comment='关注数')
    fans = Column(Text, comment='粉丝数')
    registration_duration = Column(Text, comment='注册时长')

class ZhihuContent(Base):
    __tablename__ = 'zhihu_content'
    id = Column(Integer, primary_key=True, comment='主键ID')
    content_id = Column(String(64), index=True, comment='内容ID')
    content_type = Column(Text, comment='内容类型')
    content_text = Column(Text, comment='内容文本')
    content_url = Column(Text, comment='内容URL')
    question_id = Column(String(255), comment='问题ID')
    title = Column(Text, comment='标题')
    desc = Column(Text, comment='描述')
    created_time = Column(String(32), index=True, comment='创建时间')
    updated_time = Column(Text, comment='更新时间')
    voteup_count = Column(Integer, default=0, comment='赞同数')
    comment_count = Column(Integer, default=0, comment='评论数')
    source_keyword = Column(Text, comment='来源关键词')
    user_id = Column(String(255), comment='用户ID')
    user_link = Column(Text, comment='用户链接')
    user_nickname = Column(Text, comment='用户昵称')
    user_avatar = Column(Text, comment='用户头像')
    user_url_token = Column(Text, comment='用户URL Token')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')

    # persist-1<persist1@126.com>
    # Reason: Fixed ORM model definition error, ensuring consistency with database table structure.
    # Side effects: None
    # Rollback strategy: Restore this line

class ZhihuComment(Base):
    __tablename__ = 'zhihu_comment'
    id = Column(Integer, primary_key=True, comment='主键ID')
    comment_id = Column(String(64), index=True, comment='评论ID')
    parent_comment_id = Column(String(64), comment='父评论ID')
    content = Column(Text, comment='评论内容')
    publish_time = Column(String(32), index=True, comment='发布时间')
    ip_location = Column(Text, comment='IP地址位置')
    sub_comment_count = Column(Integer, default=0, comment='子评论数')
    like_count = Column(Integer, default=0, comment='点赞数')
    dislike_count = Column(Integer, default=0, comment='点踩数')
    content_id = Column(String(64), index=True, comment='内容ID')
    content_type = Column(Text, comment='内容类型')
    user_id = Column(String(64), comment='用户ID')
    user_link = Column(Text, comment='用户链接')
    user_nickname = Column(Text, comment='用户昵称')
    user_avatar = Column(Text, comment='用户头像')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')

class ZhihuCreator(Base):
    __tablename__ = 'zhihu_creator'
    id = Column(Integer, primary_key=True, comment='主键ID')
    user_id = Column(String(64), unique=True, index=True, comment='用户ID')
    user_link = Column(Text, comment='用户链接')
    user_nickname = Column(Text, comment='用户昵称')
    user_avatar = Column(Text, comment='用户头像')
    url_token = Column(Text, comment='URL Token')
    gender = Column(Text, comment='性别')
    ip_location = Column(Text, comment='IP地址位置')
    follows = Column(Integer, default=0, comment='关注数')
    fans = Column(Integer, default=0, comment='粉丝数')
    anwser_count = Column(Integer, default=0, comment='回答数')
    video_count = Column(Integer, default=0, comment='视频数')
    question_count = Column(Integer, default=0, comment='问题数')
    article_count = Column(Integer, default=0, comment='文章数')
    column_count = Column(Integer, default=0, comment='专栏数')
    get_voteup_count = Column(Integer, default=0, comment='获赞数')
    add_ts = Column(BigInteger, comment='添加时间戳')
    last_modify_ts = Column(BigInteger, comment='最后修改时间戳')

class CollectionLog(Base):
    __tablename__ = 'collection_log'
    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    platform = Column(String(32), comment='平台')
    crawler_type = Column(String(32), comment='采集类型')
    keyword = Column(Text, comment='关键词')
    status = Column(String(32), comment='状态: running, completed, error, stopped')
    start_time = Column(String(32), comment='开始时间')
    end_time = Column(String(32), comment='结束时间')
    logs = Column(Text, comment='运行简志')
    log_file_path = Column(Text, comment='日志文件路径')
    total_count = Column(Integer, default=0, comment='采集数量')

from sqlalchemy import UniqueConstraint

class ExportHistory(Base):
    __tablename__ = 'export_history'
    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    platform = Column(String(32), nullable=False, comment='平台')
    note_id = Column(String(255), nullable=False, comment='文章/视频/笔记ID')
    export_time = Column(String(32), nullable=False, comment='导出时间')
    
    __table_args__ = (
        UniqueConstraint('platform', 'note_id', name='_platform_note_uc'),
    )

class TopicTask(Base):
    __tablename__ = 'topic_task'
    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    title = Column(Text, nullable=False, comment='主题名称')
    crawler_type = Column(String(32), default='search', comment='爬取模式')
    platforms = Column(Text, comment='多选平台，英文逗号分隔')
    keywords = Column(Text, comment='分析产出的关键词，英文逗号分隔')
    status = Column(String(32), default='pending', comment='运行状态: pending, running, completed, error, stopped')
    start_time = Column(String(32), comment='开始时间')
    end_time = Column(String(32), comment='结束时间')
    created_at = Column(DateTime, default=datetime.datetime.now, comment='创建时间')
    
    # New columns for crawling filters:
    start_date = Column(String(32), default='', comment='抓取起始日期')
    end_date = Column(String(32), default='', comment='抓取结束日期')
    max_notes_count = Column(Integer, default=20, comment='每个词最大抓取篇数')
    weibo_exclude_verified_users = Column(Integer, default=1, comment='是否去除微博认证账户(1为是,0为否)')
    max_text_length = Column(Integer, default=0, comment='最大文案字数限制(0表示不限制)')
    main_mandatory_keyword = Column(String(255), default='', comment='主关键词/必含词')
    exclude_keywords = Column(String(255), default='', comment='排除关键词/必不含词')
    search_sort_type = Column(String(32), default='latest', comment='搜索排序类型: latest, general, popular')
    enable_comments = Column(Integer, default=1, comment='是否抓取评论(1为是,0为否)')
    enable_sub_comments = Column(Integer, default=0, comment='是否抓取子评论(1为是,0为否)')
    enable_peer_filter = Column(Integer, default=1, comment='是否启用同行清洗')
    peer_filter_action = Column(String(32), default='tag', comment='同行处理策略: tag或drop')
    real_user_keywords = Column(Text, default='', comment='真实保护词')
    peer_author_keywords = Column(Text, default='', comment='同行昵称排除词')
    peer_title_keywords = Column(Text, default='', comment='营销标题排除词')
    peer_text_keywords = Column(Text, default='', comment='营销话术排除词')
    peer_emoji_threshold = Column(Integer, default=3, comment='营销Emoji排版阈值')

class TopicSubTask(Base):
    __tablename__ = 'topic_sub_task'
    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    topic_task_id = Column(Integer, index=True, comment='主题任务ID')
    platform = Column(String(32), comment='平台')
    keyword = Column(Text, comment='关键词')
    search_sort_type = Column(String(32), default='latest', comment='排序类型: latest, general, popular')
    status = Column(String(32), default='pending', comment='运行状态: pending, running, completed, failed')
    start_time = Column(String(32), comment='开始时间')
    end_time = Column(String(32), comment='结束时间')
    collected_count = Column(Integer, default=0, comment='采集数量')
    error_message = Column(Text, default='', comment='错误信息')

class FilterRecord(Base):
    __tablename__ = 'filter_record'
    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    task_id = Column(Integer, index=True, default=0, comment='所属任务ID/任务次数')
    platform = Column(String(32), index=True, comment='平台: xhs, wb, dy, ks, bili, tieba, zhihu')
    note_id = Column(String(255), index=True, default='', comment='帖子/视频ID')
    title = Column(Text, default='', comment='帖子标题')
    content = Column(Text, default='', comment='帖子正文内容')
    nickname = Column(String(255), default='', comment='作者昵称')
    user_id = Column(String(255), default='', comment='作者ID')
    filter_type = Column(String(64), index=True, comment='过滤类型: verified_user, text_length, exclude_keyword, mandatory_keyword')
    filter_reason = Column(Text, default='', comment='详细过滤原因')
    note_url = Column(Text, default='', comment='原帖链接')
    create_time = Column(String(64), default='', comment='发帖时间')
    filter_time = Column(String(64), comment='过滤拦截时间')
    add_ts = Column(BigInteger, index=True, comment='记录添加时间戳')

class MonitorTask(Base):
    __tablename__ = 'monitor_task'
    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    title = Column(String(128), default='小红书实时监控', comment='监控任务名称')
    platform = Column(String(32), default='xhs', comment='监控平台')
    keywords = Column(Text, nullable=False, comment='监控关键词')
    interval_minutes = Column(Integer, default=60, comment='巡检周期(分钟)')
    sender_email = Column(String(128), default='pagetmore@126.com', comment='发件126邮箱')
    auth_code = Column(String(128), default='GQZhDcvnAWhE7mAz', comment='126授权码')
    receiver_emails = Column(Text, default='pagetmore2@126.com', comment='接收邮箱')
    status = Column(String(32), default='stopped', comment='状态: stopped, running, waiting, auth_expired, error')
    last_run_time = Column(String(32), default='', comment='上次执行时间')
    next_run_time = Column(String(32), default='', comment='下次执行时间')
    total_runs = Column(Integer, default=0, comment='累计巡检次数')
    total_notes_found = Column(Integer, default=0, comment='累计捕获新帖')
    total_emails_sent = Column(Integer, default=0, comment='累计发送邮件数')
    batch_count = Column(Integer, default=0, comment='当前分段批次数')
    is_crawling = Column(Integer, default=0, comment='爬虫是否正在抓取')
    last_note_id = Column(String(255), default='', comment='最新捕获笔记ID')
    error_message = Column(Text, default='', comment='错误信息')
    extra_config = Column(Text, default='', comment='扩展过滤与爬虫配置JSON')
    created_at = Column(DateTime, default=datetime.datetime.now, comment='创建时间')

class MonitorRecord(Base):
    __tablename__ = 'monitor_record'
    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    task_id = Column(Integer, index=True, default=0, comment='所属监控任务ID')
    run_time = Column(String(32), comment='执行时间')
    notes_count = Column(Integer, default=0, comment='当次发现新笔记数')
    email_sent = Column(Integer, default=0, comment='是否已发送邮件(1是,0否)')
    batch_type = Column(String(32), default='chunk_ongoing', comment='批次类型: chunk_ongoing, chunk_completed, auth_expired')
    note_titles = Column(Text, default='', comment='发现的笔记标题摘要')
    status = Column(String(32), default='success', comment='状态: success, auth_expired, error')
    message = Column(Text, default='', comment='日志详情')

