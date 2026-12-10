CREATE TABLE bilibili_video (
	id INTEGER NOT NULL, 
	video_id BIGINT NOT NULL, 
	video_url TEXT NOT NULL, 
	user_id BIGINT, 
	nickname TEXT, 
	avatar TEXT, 
	liked_count INTEGER, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	video_type TEXT, 
	title TEXT, 
	"desc" TEXT, 
	create_time BIGINT, 
	disliked_count TEXT, 
	video_play_count TEXT, 
	video_favorite_count TEXT, 
	video_share_count TEXT, 
	video_coin_count TEXT, 
	video_danmaku TEXT, 
	video_comment TEXT, 
	video_cover_url TEXT, 
	source_keyword TEXT, 
	PRIMARY KEY (id)
);

CREATE TABLE bilibili_video_comment (
	id INTEGER NOT NULL, 
	user_id VARCHAR(255), 
	nickname TEXT, 
	sex TEXT, 
	sign TEXT, 
	avatar TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	comment_id BIGINT, 
	video_id BIGINT, 
	content TEXT, 
	create_time BIGINT, 
	sub_comment_count TEXT, 
	parent_comment_id VARCHAR(255), 
	like_count TEXT, 
	PRIMARY KEY (id)
);

CREATE TABLE bilibili_up_info (
	id INTEGER NOT NULL, 
	user_id BIGINT, 
	nickname TEXT, 
	sex TEXT, 
	sign TEXT, 
	avatar TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	total_fans INTEGER, 
	total_liked INTEGER, 
	user_rank INTEGER, 
	is_official INTEGER, 
	PRIMARY KEY (id)
);

CREATE TABLE bilibili_contact_info (
	id INTEGER NOT NULL, 
	up_id BIGINT, 
	fan_id BIGINT, 
	up_name TEXT, 
	fan_name TEXT, 
	up_sign TEXT, 
	fan_sign TEXT, 
	up_avatar TEXT, 
	fan_avatar TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	PRIMARY KEY (id)
);

CREATE TABLE bilibili_up_dynamic (
	id INTEGER NOT NULL, 
	dynamic_id BIGINT, 
	user_id VARCHAR(255), 
	user_name TEXT, 
	text TEXT, 
	type TEXT, 
	pub_ts BIGINT, 
	total_comments INTEGER, 
	total_forwards INTEGER, 
	total_liked INTEGER, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	PRIMARY KEY (id)
);

CREATE TABLE douyin_aweme (
	id INTEGER NOT NULL, 
	user_id VARCHAR(255), 
	sec_uid VARCHAR(255), 
	short_user_id VARCHAR(255), 
	user_unique_id VARCHAR(255), 
	nickname TEXT, 
	avatar TEXT, 
	user_signature TEXT, 
	ip_location TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	aweme_id BIGINT, 
	aweme_type TEXT, 
	title TEXT, 
	"desc" TEXT, 
	create_time BIGINT, 
	liked_count TEXT, 
	comment_count TEXT, 
	share_count TEXT, 
	collected_count TEXT, 
	aweme_url TEXT, 
	cover_url TEXT, 
	video_download_url TEXT, 
	music_download_url TEXT, 
	note_download_url TEXT, 
	source_keyword TEXT, 
	PRIMARY KEY (id)
);

CREATE TABLE douyin_aweme_comment (
	id INTEGER NOT NULL, 
	user_id VARCHAR(255), 
	sec_uid VARCHAR(255), 
	short_user_id VARCHAR(255), 
	user_unique_id VARCHAR(255), 
	nickname TEXT, 
	avatar TEXT, 
	user_signature TEXT, 
	ip_location TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	comment_id BIGINT, 
	aweme_id BIGINT, 
	content TEXT, 
	create_time BIGINT, 
	sub_comment_count TEXT, 
	parent_comment_id VARCHAR(255), 
	like_count TEXT, 
	pictures TEXT, 
	PRIMARY KEY (id)
);

CREATE TABLE dy_creator (
	id INTEGER NOT NULL, 
	user_id VARCHAR(255), 
	nickname TEXT, 
	avatar TEXT, 
	ip_location TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	"desc" TEXT, 
	gender TEXT, 
	follows TEXT, 
	fans TEXT, 
	interaction TEXT, 
	videos_count VARCHAR(255), 
	PRIMARY KEY (id)
);

CREATE TABLE kuaishou_video (
	id INTEGER NOT NULL, 
	user_id VARCHAR(64), 
	nickname TEXT, 
	avatar TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	video_id VARCHAR(255), 
	video_type TEXT, 
	title TEXT, 
	"desc" TEXT, 
	create_time BIGINT, 
	liked_count TEXT, 
	viewd_count TEXT, 
	video_url TEXT, 
	video_cover_url TEXT, 
	video_play_url TEXT, 
	source_keyword TEXT, 
	PRIMARY KEY (id)
);

CREATE TABLE kuaishou_video_comment (
	id INTEGER NOT NULL, 
	user_id TEXT, 
	nickname TEXT, 
	avatar TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	comment_id BIGINT, 
	video_id VARCHAR(255), 
	content TEXT, 
	create_time BIGINT, 
	sub_comment_count TEXT, 
	PRIMARY KEY (id)
);

CREATE TABLE weibo_note (
	id INTEGER NOT NULL, 
	user_id VARCHAR(255), 
	nickname TEXT, 
	avatar TEXT, 
	gender TEXT, 
	profile_url TEXT, 
	ip_location TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	note_id BIGINT, 
	content TEXT, 
	create_time BIGINT, 
	create_date_time VARCHAR(255), 
	liked_count TEXT, 
	comments_count TEXT, 
	shared_count TEXT, 
	note_url TEXT, 
	source_keyword TEXT, 
	user_fans_count TEXT, 
	PRIMARY KEY (id)
);

CREATE TABLE weibo_note_comment (
	id INTEGER NOT NULL, 
	user_id VARCHAR(255), 
	nickname TEXT, 
	avatar TEXT, 
	gender TEXT, 
	profile_url TEXT, 
	ip_location TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	comment_id BIGINT, 
	note_id BIGINT, 
	content TEXT, 
	create_time BIGINT, 
	create_date_time VARCHAR(255), 
	comment_like_count TEXT, 
	sub_comment_count TEXT, 
	parent_comment_id VARCHAR(255), 
	PRIMARY KEY (id)
);

CREATE TABLE weibo_creator (
	id INTEGER NOT NULL, 
	user_id VARCHAR(255), 
	nickname TEXT, 
	avatar TEXT, 
	ip_location TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	"desc" TEXT, 
	gender TEXT, 
	follows TEXT, 
	fans TEXT, 
	tag_list TEXT, 
	PRIMARY KEY (id)
);

CREATE TABLE xhs_creator (
	id INTEGER NOT NULL, 
	user_id VARCHAR(255), 
	nickname TEXT, 
	avatar TEXT, 
	ip_location TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	"desc" TEXT, 
	gender TEXT, 
	follows TEXT, 
	fans TEXT, 
	interaction TEXT, 
	tag_list TEXT, is_insurance_sales INTEGER DEFAULT -1, insurance_sales_reason TEXT DEFAULT '', 
	insurance_sales_source VARCHAR(32) DEFAULT '', insurance_checked_ts BIGINT DEFAULT 0, recent_note_titles TEXT DEFAULT '', 
	affluence_score INTEGER DEFAULT -1, affluence_reason TEXT DEFAULT '', affluence_source VARCHAR(32) DEFAULT '', affluence_checked_ts BIGINT DEFAULT 0,
	PRIMARY KEY (id)
);

CREATE TABLE xhs_note (
	id INTEGER NOT NULL, 
	user_id VARCHAR(255), 
	nickname TEXT, 
	avatar TEXT, 
	ip_location TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	note_id VARCHAR(255), 
	type TEXT, 
	title TEXT, 
	"desc" TEXT, 
	video_url TEXT, 
	time BIGINT, 
	last_update_time BIGINT, 
	liked_count TEXT, 
	collected_count TEXT, 
	comment_count TEXT, 
	share_count TEXT, 
	image_list TEXT, 
	tag_list TEXT, 
	note_url TEXT, 
	source_keyword TEXT, 
	user_fans_count TEXT, 
	xsec_token TEXT, 
	comments TEXT, quality_tag VARCHAR(32) DEFAULT 'normal', quality_reason TEXT DEFAULT '', 
	ai_is_marketing INTEGER DEFAULT -1, has_real_user_voice INTEGER DEFAULT -1, 
	real_user_voice_location VARCHAR(32) DEFAULT '', real_user_voice_times TEXT DEFAULT '', real_user_voice_comments TEXT DEFAULT '', ai_tag_reason TEXT DEFAULT '', 
	ai_model VARCHAR(64) DEFAULT '', ai_tagged_ts BIGINT DEFAULT 0, creator_is_insurance_sales INTEGER DEFAULT -1, creator_insurance_reason TEXT DEFAULT '', insurance_type VARCHAR(64) DEFAULT '', is_pushed INTEGER DEFAULT 0, collect_source VARCHAR(16) DEFAULT '',
	affluence_score INTEGER DEFAULT -1, affluence_reason TEXT DEFAULT '',
	PRIMARY KEY (id)
);

CREATE TABLE xhs_note_comment (
	id INTEGER NOT NULL, 
	user_id VARCHAR(255), 
	nickname TEXT, 
	avatar TEXT, 
	ip_location TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	comment_id VARCHAR(255), 
	create_time BIGINT, 
	note_id VARCHAR(255), 
	content TEXT, 
	sub_comment_count INTEGER, 
	pictures TEXT, 
	parent_comment_id VARCHAR(255), 
	like_count TEXT, 
	affluence_score INTEGER DEFAULT -1, affluence_reason TEXT DEFAULT '',
	PRIMARY KEY (id)
);

CREATE TABLE tieba_note (
	id INTEGER NOT NULL, 
	note_id VARCHAR(644), 
	title TEXT, 
	"desc" TEXT, 
	note_url TEXT, 
	publish_time VARCHAR(255), 
	user_link TEXT, 
	user_nickname TEXT, 
	user_avatar TEXT, 
	tieba_id VARCHAR(255), 
	tieba_name TEXT, 
	tieba_link TEXT, 
	total_replay_num INTEGER, 
	total_replay_page INTEGER, 
	ip_location TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	source_keyword TEXT, 
	PRIMARY KEY (id)
);

CREATE TABLE tieba_comment (
	id INTEGER NOT NULL, 
	comment_id VARCHAR(255), 
	parent_comment_id VARCHAR(255), 
	content TEXT, 
	user_link TEXT, 
	user_nickname TEXT, 
	user_avatar TEXT, 
	tieba_id VARCHAR(255), 
	tieba_name TEXT, 
	tieba_link TEXT, 
	publish_time VARCHAR(255), 
	ip_location TEXT, 
	sub_comment_count INTEGER, 
	note_id VARCHAR(255), 
	note_url TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	PRIMARY KEY (id)
);

CREATE TABLE tieba_creator (
	id INTEGER NOT NULL, 
	user_id VARCHAR(64), 
	user_name TEXT, 
	nickname TEXT, 
	avatar TEXT, 
	ip_location TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	gender TEXT, 
	follows TEXT, 
	fans TEXT, 
	registration_duration TEXT, 
	PRIMARY KEY (id)
);

CREATE TABLE zhihu_content (
	id INTEGER NOT NULL, 
	content_id VARCHAR(64), 
	content_type TEXT, 
	content_text TEXT, 
	content_url TEXT, 
	question_id VARCHAR(255), 
	title TEXT, 
	"desc" TEXT, 
	created_time VARCHAR(32), 
	updated_time TEXT, 
	voteup_count INTEGER, 
	comment_count INTEGER, 
	source_keyword TEXT, 
	user_id VARCHAR(255), 
	user_link TEXT, 
	user_nickname TEXT, 
	user_avatar TEXT, 
	user_url_token TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	PRIMARY KEY (id)
);

CREATE TABLE zhihu_comment (
	id INTEGER NOT NULL, 
	comment_id VARCHAR(64), 
	parent_comment_id VARCHAR(64), 
	content TEXT, 
	publish_time VARCHAR(32), 
	ip_location TEXT, 
	sub_comment_count INTEGER, 
	like_count INTEGER, 
	dislike_count INTEGER, 
	content_id VARCHAR(64), 
	content_type TEXT, 
	user_id VARCHAR(64), 
	user_link TEXT, 
	user_nickname TEXT, 
	user_avatar TEXT, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	PRIMARY KEY (id)
);

CREATE TABLE zhihu_creator (
	id INTEGER NOT NULL, 
	user_id VARCHAR(64), 
	user_link TEXT, 
	user_nickname TEXT, 
	user_avatar TEXT, 
	url_token TEXT, 
	gender TEXT, 
	ip_location TEXT, 
	follows INTEGER, 
	fans INTEGER, 
	anwser_count INTEGER, 
	video_count INTEGER, 
	question_count INTEGER, 
	article_count INTEGER, 
	column_count INTEGER, 
	get_voteup_count INTEGER, 
	add_ts BIGINT, 
	last_modify_ts BIGINT, 
	PRIMARY KEY (id)
);

CREATE TABLE collection_log (
	id INTEGER NOT NULL, 
	platform VARCHAR(32), 
	crawler_type VARCHAR(32), 
	keyword TEXT, 
	status VARCHAR(32), 
	start_time VARCHAR(32), 
	end_time VARCHAR(32), 
	logs TEXT, 
	log_file_path TEXT, 
	total_count INTEGER, 
	PRIMARY KEY (id)
);

CREATE TABLE export_history (
	id INTEGER NOT NULL, 
	platform VARCHAR(32) NOT NULL, 
	note_id VARCHAR(255) NOT NULL, 
	export_time VARCHAR(32) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT _platform_note_uc UNIQUE (platform, note_id)
);

CREATE TABLE topic_task (
	id INTEGER NOT NULL, 
	title TEXT NOT NULL, 
	crawler_type VARCHAR(32), 
	platforms TEXT, 
	keywords TEXT, 
	status VARCHAR(32), 
	start_time VARCHAR(32), 
	end_time VARCHAR(32), 
	created_at DATETIME, 
	start_date VARCHAR(32), 
	end_date VARCHAR(32), 
	max_notes_count INTEGER, 
	weibo_exclude_verified_users INTEGER, 
	max_text_length INTEGER, 
	main_mandatory_keyword VARCHAR(255), 
	exclude_keywords VARCHAR(255), 
	search_sort_type VARCHAR(32), 
	enable_comments INTEGER, 
	enable_sub_comments INTEGER, enable_peer_filter INTEGER DEFAULT 1, peer_filter_action VARCHAR(32) DEFAULT 'tag', real_user_keywords TEXT DEFAULT '', peer_author_keywords TEXT DEFAULT '', peer_title_keywords TEXT DEFAULT '', peer_text_keywords TEXT DEFAULT '', peer_emoji_threshold INTEGER DEFAULT 3, 
	PRIMARY KEY (id)
);

CREATE TABLE topic_sub_task (
	id INTEGER NOT NULL, 
	topic_task_id INTEGER, 
	platform VARCHAR(32), 
	keyword TEXT, 
	search_sort_type VARCHAR(32), 
	status VARCHAR(32), 
	start_time VARCHAR(32), 
	end_time VARCHAR(32), 
	collected_count INTEGER, 
	error_message TEXT, 
	PRIMARY KEY (id)
);

CREATE TABLE filter_record (
	id INTEGER NOT NULL, 
	task_id INTEGER, 
	platform VARCHAR(32), 
	note_id VARCHAR(255), 
	title TEXT, 
	content TEXT, 
	nickname VARCHAR(255), 
	user_id VARCHAR(255), 
	filter_type VARCHAR(64), 
	filter_reason TEXT, 
	note_url TEXT, 
	create_time VARCHAR(64), 
	filter_time VARCHAR(64), 
	add_ts BIGINT, 
	PRIMARY KEY (id)
);

CREATE TABLE xhs_note_meta_cache (
	id INTEGER NOT NULL, 
	note_id VARCHAR(255) NOT NULL, 
	post_time_ms BIGINT NOT NULL, 
	post_date VARCHAR(16) NOT NULL, 
	source_keyword TEXT, 
	updated_ts BIGINT NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (note_id)
);
CREATE INDEX ix_xhs_note_meta_cache_note_id ON xhs_note_meta_cache (note_id);
CREATE INDEX ix_xhs_note_meta_cache_post_date ON xhs_note_meta_cache (post_date);
CREATE INDEX ix_xhs_note_meta_cache_updated_ts ON xhs_note_meta_cache (updated_ts);

