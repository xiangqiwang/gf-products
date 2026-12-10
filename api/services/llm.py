# -*- coding: utf-8 -*-
import os
import json
import re
from typing import List
import httpx
import config
from tools.utils import utils

# Fallback keyword rules dictionary
FALLBACK_RULES = {
    "编程": ["编程兼职", "编程副业", "程序员接单", "自学编程", "编程入门"],
    "代码": ["代码接单", "写代码兼职", "程序员副业", "Python兼职", "前端开发"],
    "开发": ["独立开发", "外包开发", "软件开发兼职", "小程序开发", "系统设计"],
    "副业": ["副业推荐", "在家副业", "副业搞钱", "下班副业", "程序员副业"],
    "兼职": ["学生兼职", "线上兼职", "兼职搞钱", "程序员兼职", "编程兼职"],
    "自媒体": ["自媒体运营", "小红书运营", "自媒体起号", "做博主", "爆款笔记"],
    "运营": ["小红书运营", "抖音运营", "账号运营", "流量密码", "涨粉技巧"],
    "美食": ["美食探店", "美食教程", "家常菜", "减脂餐", "探店博主"],
    "穿搭": ["日常穿搭", "男生穿搭", "女生穿搭", "平价穿搭", "穿搭博主"],
    "美妆": ["化妆教程", "好物分享", "平价彩妆", "新手化妆", "护肤分享"],
    "保险": ["保险退保", "保险理赔纠纷", "拒赔怎么维权", "车险理赔流程", "重疾险避坑"],
    "平安": ["平安保险退保", "平安车险理赔", "平安客服投诉", "平安金融退保", "平安宠物险虚假宣传"]
}

async def generate_keywords_from_topic(topic_title: str) -> List[str]:
    """
    Generate related search keywords from a topic title.
    Attempts to call DeepSeek API first, then Gemini API,
    and falls back to local rule-based expander.
    """
    deepseek_api_key = os.getenv("DEEPSEEK_API_KEY") or getattr(config, "DEEPSEEK_API_KEY", "")
    
    # 情感与意向分析：提取负面/维权/避坑等关键字
    negative_words = ["投诉", "起诉", "举报", "维权", "曝光", "套路", "纠纷", "退保", "拒赔", "假", "吐槽", "避雷", "骗"]
    is_negative = any(word in topic_title for word in negative_words)
    
    prompt = (
        f"你是一个自媒体舆情与数据分析专家。请根据以下的主题词，进行“深度多维度联想与细分场景拓展”（拒绝只返回同义词或近义词），拓展出10-12个最适合在社交媒体（如小红书、抖音、微博）上搜索的相关舆情/话题关键词。\n\n"
        f"**核心原则**：\n"
        f"1. **拒绝同义词/近义词转写**：绝对不要只进行词汇替换（例如输入“投诉平安保险”，不能只返回“起诉平安保险”、“举报平安保险”等同义词）。\n"
        f"2. **多维度细化拓展（须包含以下维度，每个维度提供2-3个词）**：\n"
        f"   - **具体细分业务/险种/场景**：如“平安车险不理赔”、“平安宠物险虚假宣传”、“平安重疾险”\n"
        f"   - **痛点/投诉/避坑场景**：如“平安保险退保扣费”、“平安保险理赔纠纷”、“避雷平安保险”\n"
        f"   - **维权与吐槽行为**：如“平安保险诱导消费怎么投诉”、“平安保险套路”\n"
        f"   - **社交平台长尾搜索习惯**：如“平安保险到底值不值得买”、“平安保险真实感受”\n"
        f"3. **符合社交平台搜索习惯**：以网民日常发帖、吐槽、避雷或维权搜索的精准中文词组为主，不要加任何标点符号。\n"
        f"4. **只返回关键词列表，用英文逗号或中文逗号分隔**，例如：关键词1,关键词2,关键词3,关键词4,关键词5,关键词6,关键词7,关键词8,关键词9,关键词10\n"
        f"5. **绝对不要**包含任何多余的解释、问候、序号或Markdown标记。\n\n"
        f"主题：{topic_title}"
    )

    if deepseek_api_key:
        try:
            utils.logger.info(f"[LLM] Attempting DeepSeek keyword analysis for topic: {topic_title}")
            url = "https://api.deepseek.com/chat/completions"
            headers = {
                "Authorization": f"Bearer {deepseek_api_key}",
                "Content-Type": "application/json"
            }
            
            payload = {
                "model": "deepseek-v4-flash",
                "messages": [
                    {"role": "user", "content": prompt}
                ],
                "temperature": 0.3
            }
            
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.post(url, json=payload, headers=headers)
                if response.status_code == 200:
                    data = response.json()
                    text_out = data["choices"][0]["message"]["content"].strip()
                    if "```" in text_out:
                        text_out = text_out.replace("```text", "").replace("```", "").strip()
                    
                    # Split by both English and Chinese commas, or newlines
                    keywords = [kw.strip() for kw in re.split(r'[,，\n]', text_out) if kw.strip()]
                    if keywords:
                        utils.logger.info(f"[LLM] DeepSeek keyword analysis success: {keywords}")
                        return keywords[:12]
                else:
                    utils.logger.warning(f"[LLM] DeepSeek API returned status {response.status_code}: {response.text}, trying fallback.")
        except Exception as e:
            utils.logger.error(f"[LLM] DeepSeek API error: {e}, trying fallback.")
  
    # Try Gemini as fallback
    gemini_api_key = os.getenv("GEMINI_API_KEY") or getattr(config, "GEMINI_API_KEY", "")
    if gemini_api_key:
        try:
            utils.logger.info(f"[LLM] Attempting Gemini keyword analysis for topic: {topic_title}")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={gemini_api_key}"
            
            payload = {
                "contents": [{
                    "parts": [{
                        "text": prompt
                    }]
                }]
            }
            
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.post(url, json=payload)
                if response.status_code == 200:
                    data = response.json()
                    text_out = data["contents"][0]["parts"][0]["text"].strip()
                    if "```" in text_out:
                        text_out = text_out.replace("```text", "").replace("```", "").strip()
                    
                    # Split by both English and Chinese commas, or newlines
                    keywords = [kw.strip() for kw in re.split(r'[,，\n]', text_out) if kw.strip()]
                    if keywords:
                        utils.logger.info(f"[LLM] Gemini keyword analysis success: {keywords}")
                        return keywords[:12]
                
                utils.logger.warning(f"[LLM] Gemini API returned status {response.status_code}, falling back to local expander.")
        except Exception as e:
            utils.logger.error(f"[LLM] Gemini API error: {e}, falling back to local expander.")

    # Fallback logic
    utils.logger.info(f"[LLM] Using rule-based local expander for topic: {topic_title}")
    
    # Try to find a match in the fallback rules
    matched_kws = []
    for key, val in FALLBACK_RULES.items():
        if key in topic_title:
            matched_kws.extend(val)
            
    # Remove duplicates preserving order
    unique_kws = []
    for kw in matched_kws:
        if kw not in unique_kws:
            unique_kws.append(kw)
            
    # If not enough keywords, generate programmatic variations based on intent
    clean_title = topic_title.strip()
    if len(unique_kws) < 10:
        if is_negative:
            variations = [
                f"{clean_title}套路",
                f"{clean_title}避坑",
                f"{clean_title}曝光",
                f"{clean_title}吐槽",
                f"{clean_title}解决办法",
                f"{clean_title}怎么投诉",
                f"{clean_title}纠纷",
                f"{clean_title}被骗"
            ]
        else:
            variations = [
                f"{clean_title}推荐",
                f"{clean_title}避坑指南",
                f"{clean_title}真实感受",
                f"{clean_title}评测",
                f"{clean_title}怎么样",
                f"{clean_title}体验",
                f"{clean_title}干货",
                f"{clean_title}日常"
            ]
        for var in variations:
            if var not in unique_kws:
                unique_kws.append(var)
                
    return unique_kws[:10]
