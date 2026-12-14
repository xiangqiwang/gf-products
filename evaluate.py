#!/usr/bin/env python3
"""
舆情线索成交意向评估脚本 v3
对 Excel 中每行数据进行 AI 分析，评估用户保险购买意向（高/中/低），
并对"高"意向的线索给出原因分析。

核心逻辑：
  - 高意向：真实用户有明确保险购买/续保/询价需求
  - 中意向：用户有潜在保险需求但未明确表达购买意向
  - 低意向：广告、销售推广、科普攻略、不相关内容

关键甄别点：
  1. 保险销售人员的推广帖 → 低
  2. 自媒体/KOL 的科普攻略 → 低
  3. 完全不相关的内容（航班、二手车等）→ 低
  4. 混入其他险种的内容 → 需跨sheet判断
"""

import openpyxl
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
import re
from datetime import datetime

import os
from pathlib import Path

INPUT_FILE = os.getenv('EVALUATE_INPUT_FILE', str(Path(__file__).parent / 'demo_input.xlsx'))
OUTPUT_FILE = os.getenv('EVALUATE_OUTPUT_FILE', str(Path(__file__).parent / 'demo_output_评估结果.xlsx'))


# ============================================================
# 通用辅助函数
# ============================================================

def _is_sales_agent(author: str, text: str) -> bool:
    """
    判断发帖人是否为保险销售人员/从业者。
    通过昵称和话术特征综合判断。
    """
    author_lower = author.lower() if author else ''

    # 昵称中包含保险从业标识
    agent_name_signals = [
        r'(保险|车险|险.*人|平安|人保|太平洋|人寿|泰康)',
        r'(理赔|保障|保费)',
        r'(经纪|代理|顾问|规划师|经理|业务员)',
        r'(讲干货|攻略|保障攻略)',
        r'(险险通|保平安)',
    ]
    name_score = sum(1 for p in agent_name_signals if re.search(p, author_lower))
    if name_score >= 1:
        return True

    # 话术中的销售特征（多个叠加才判定）
    sales_talk = [
        r'(快来联系我|私信我|找我|滴滴我|加我)',
        r'(限时优惠|⚡极速报价|免费报价|报价免费)',
        r'(发我行驶证|提供车架号|投保资料)',
        r'(官方出价|官方.*渠道|正规渠道)',
        r'(开单|出单|出他这单)',
        r'(坐标|坐标：)',
        r'(#.*不一样的保.*从业者|#.*销售|#.*业务员)',
        r'(各位车主|朋友们.*快来|早续保.*早安心)',
        r'(惠州|揭阳|大成都|宜兴|合肥).*?(报价|出单)',
    ]
    sales_score = sum(1 for p in sales_talk if re.search(p, text))
    return sales_score >= 2


def _is_content_creator_post(text: str) -> bool:
    """
    判断是否为自媒体/KOL发布的科普/攻略/营销内容。
    """
    tutorial_signals = [
        r'(攻略|干货|指南|科普|教程|手把手|保姆级|一文看懂|一篇看懂)',
        r'(必看|必收藏|建议收藏|收藏备用|码住)',
        r'(老司机教|教你|教会.*买|照着.*抄)',
        r'(省.*钱|省.*半|不花冤枉钱|别乱花钱|不踩坑)',
        r'(一次性讲|讲清楚|讲明白|大白话)',
        r'(图\d|图一|第一篇|第二篇)',
        r'(强烈.*安利|给大家.*安利)',
        r'(必买|不用买|建议.*买|不建议)',
    ]
    structured_signals = [
        r'[一二三四五六七八九十][、\.]',
        r'(✅.*\n.*✅|❌.*\n.*❌)',
        r'(▪️.*\n.*▪️)',
        r'(\[一R\]|\[二R\]|\[三R\])',
        r'(1️⃣.*2️⃣|①.*②)',
    ]
    professional_signals = [
        r'(次日.*生效|即日生效|主要保障如下)',
        r'(保障内容|保障范围|免责条款|投保须知)',
        r'(核心原因|自主定价系数|车险综改|报行合一)',
        r'(小编|给大家|给宝子|宝子们)',
        r'(常见.*误区|避雷.*❗|划重点)',
        r'(今天.*整理|今天.*讲清楚|今天.*扒)',
        r'(推荐.*购买方案|配置思路)',
    ]

    score = 0
    for patterns in [tutorial_signals, structured_signals, professional_signals]:
        for p in patterns:
            if re.search(p, text):
                score += 1
    return score >= 2


def _generate_reason(intent_tags: list[str]) -> str:
    """根据意向标签生成简要原因分析。"""
    tag_to_reason = {
        '主动询价': '用户主动询价/比价，有明确购买意向',
        '即将到期': '保险即将到期，有续保刚需',
        '险种咨询': '用户主动咨询险种选择，处于决策阶段',
        '事件触发': '近期发生相关事件，触发保险需求',
        '分享经历': '用户分享真实保险经历，有实际保险需求',
        '理赔咨询': '用户咨询理赔问题，已有保险意识',
        '宠物保险': '用户表达宠物保险购买需求',
        '寻找业务员': '用户主动寻找保险业务员，准备购买',
        '价格对比': '用户正在对比保险价格，处于购买决策期',
        '家财险需求': '用户因风险事件关注家财险购买',
        '租房保险': '用户有租房保险需求',
    }
    reasons = []
    seen = set()
    for tag in intent_tags:
        r = tag_to_reason.get(tag, f'用户表现出{tag}特征')
        if r not in seen:
            reasons.append(r)
            seen.add(r)
    return '；'.join(reasons)


# ============================================================
# 非车险评估
# ============================================================

def evaluate_non_vehicle(title: str, desc: str, author: str) -> tuple[str, str]:
    """评估非车险线索的成交意向。返回 (意向等级, 原因分析)"""
    text = f"{title} {desc}"

    # ===== 第一步：排除完全不相关内容 =====
    irrelevant_patterns = [
        r'(航班延误|飞机延误|航空公司|深航|山航|国泰|东航|南航|海航|西部航空)',
        r'(机场|登机|航班取消|航班.*延误|延误.*航班)',
        r'(延误险.*稳赚|延误.*赔偿.*航)',
        r'(法国.*住宅|极简.*住宅|保障.*住宅|社会住宅|生态住宅)',
        r'(建筑设计|装修风格|室内设计|景观设计)',
        r'(二手车|新车.*落地|车况|上牌|行驶.*公里|提车)',
        r'(包车|租车|大巴|婚车)',
        r'(丢行李|行李.*丢|行李箱)',
        r'(保租房|公租房|人才房|安居房|保障.*租赁住房)',  # 保障性住房≠保险
        r'(旅游攻略|打卡|探店)',
        r'(列车|火车|高铁)',
        r'(五险一金|社保|公积金|医保报销)',  # 社保非商业保险
    ]

    for pattern in irrelevant_patterns:
        if re.search(pattern, text):
            # 例外：用户提到"延误险该买哪个"等有购买意图
            if re.search(r'(想买|该买|买.*哪|推荐.*险|哪个.*延误险)', text):
                break
            return ('低', '')

    # ===== 第二步：排除销售人员/从业者帖 =====
    if _is_sales_agent(author, text):
        return ('低', '')

    # ===== 第三步：排除广告/推广内容 =====
    ad_signals = [
        r'(保险经纪人|保险代理|保险销售|保险顾问|保险规划师)',
        r'(欢迎咨询|欢迎私信|欢迎了解|随时为.*服务)',
        r'(投保链接|扫码投保|点击购买|立即投保|限时优惠)',
        r'(保险节|保险.*宣传日|保险公众宣传|全民.*保险)',
        r'(保费.*\d+元.*年|保额\d+万)',
        r'(平安晴话|保险的作用|保险.*守护|最坚实的后盾)',
        r'(海报宣传单|宣传海报)',
        r'(次日.*生效.*家财险|主要保障如下)',
        r'(政府指导产品)',
        r'(趁早买保险|赶紧买保险)(?!.*[？?])',  # 催促购买的非提问话术
    ]
    ad_score = sum(1 for p in ad_signals if re.search(p, text))
    if ad_score >= 2:
        return ('低', '')

    # ===== 第四步：排除科普/攻略类内容 =====
    if _is_content_creator_post(text):
        # 例外：作者自述"我自己在选"
        if re.search(r'(我自己|我家|我的猫|我的狗).*(买了|选了|投了|在选|在看)', text):
            pass
        else:
            return ('低', '')

    # ===== 第五步：空内容 =====
    if len(text.strip()) < 10:
        return ('低', '')

    # ===== 第六步：高意向判定 =====
    high_tags = []

    # 信号1：用户主动询价/寻求推荐（必须是用户提问而非教学）
    if re.search(r'(想买|要买|打算买|准备买|考虑买|该买|需要买|想投保|要投保)', text):
        if not re.search(r'(给大家|教你|分享给|推荐给)', text):
            high_tags.append('主动询价')
    if re.search(r'(怎么买|如何买|在哪买|哪里买|怎么选|如何选)', text):
        if re.search(r'[？?]', text) or re.search(r'(求|请问|有没有|谁知道)', text):
            high_tags.append('主动询价')
    if re.search(r'(哪个.*好|哪家.*好|买哪个|选哪个|哪款)', text):
        if re.search(r'[？?]', text):
            high_tags.append('主动询价')
    if re.search(r'(求推荐|有推荐|帮.*推荐|推荐一下)', text):
        if re.search(r'[？?]|求|🥹|🙏', text):
            high_tags.append('主动询价')
    if re.search(r'(多少钱|报个价|询价)', text):
        if re.search(r'[？?]', text) or re.search(r'(想知道|谁能|帮忙)', text):
            high_tags.append('主动询价')
    if re.search(r'(划算吗|值得.*吗|靠谱吗|合适吗|贵吗)', text):
        if re.search(r'[？?]', text) and re.search(r'(保险|险)', text):
            high_tags.append('主动询价')

    # 信号2：到期续保（用户自述）
    if re.search(r'(即将到期|快到期|马上到期|要到期了|下个月到期|这个月到期)', text):
        if re.search(r'(保险|险)', text):
            high_tags.append('即将到期')
    if re.search(r'续保', text) and re.search(r'(我|我的|本人|我家)', text):
        high_tags.append('即将到期')

    # 信号3：事件触发需求（用户自述受灾/担忧）
    if re.search(r'(台风|暴雨|洪水|地震|火灾)', text):
        if re.search(r'(我家|我的|家里|自己的).*(损|坏|淹|泡|裂|漏)', text):
            high_tags.append('事件触发')
        elif re.search(r'(该不该买|要不要买|有必要买|来得及吗|现在买).*(保险|家财)', text):
            if re.search(r'[？?]', text):  # 必须是提问
                high_tags.append('事件触发')

    # 信号4：宠物保险购买需求（用户自述）
    if re.search(r'(宠物.*保|宠物.*医保|宠物.*险)', text):
        if re.search(r'(我|我家|我的|咱|自己).*(买|选|投|看|对比|考虑|纠结)', text):
            high_tags.append('宠物保险')
        elif re.search(r'(想买|打算买|要买|该买|值得买)', text):
            if not re.search(r'(给大家|教你|告诉)', text):
                high_tags.append('宠物保险')
        elif re.search(r'(划算吗|靠谱吗|有用吗)', text):
            if re.search(r'[？?]', text):
                high_tags.append('宠物保险')
        elif re.search(r'(求推荐|推荐.*宠物)', text):
            high_tags.append('宠物保险')

    # 信号5：家财险主动需求（用户自己要买）
    if re.search(r'家财险', text):
        if re.search(r'(我|自己|家里|该|想|要|准备).*(买|投|选)', text):
            if re.search(r'[？?]', text) or re.search(r'(想|该|要|准备)', text):
                high_tags.append('家财险需求')

    # 信号6：延误险购买需求
    if re.search(r'延误险', text):
        if re.search(r'(该买|买哪|推荐|哪个)', text) and re.search(r'[？?]', text):
            high_tags.append('主动询价')

    if high_tags and ad_score == 0:
        return ('高', _generate_reason(high_tags))

    # ===== 第七步：中意向判定 =====
    medium_signals = 0

    if re.search(r'(保险.*有必要|有必要.*保险|需要.*保险吗|要不要买)', text):
        medium_signals += 1
    if re.search(r'(理赔|报销|赔偿|出险|赔付)', text):
        if re.search(r'(我|我的|本人|自己)', text):
            medium_signals += 1
    if re.search(r'(担心|怕|焦虑|心慌).*(风险|出事|损失)', text):
        medium_signals += 1
    if re.search(r'(宠物|猫|狗).*(生病|看病|医院|治疗|花了|费用)', text):
        if re.search(r'(保险|医保|报销)', text):
            medium_signals += 1
    if re.search(r'(避雷|踩坑).*(保险|险)', text):
        if re.search(r'(我|我的|亲身)', text):
            medium_signals += 1
    # 用户提问特征
    is_user_question = bool(re.search(r'[？?]', text)) and \
                       bool(re.search(r'(保险|险种|保费|投保|理赔|家财)', text))
    if is_user_question and not _is_content_creator_post(text):
        medium_signals += 1

    if medium_signals >= 1 and ad_score == 0:
        return ('中', '')

    return ('低', '')


# ============================================================
# 车险评估
# ============================================================

def evaluate_vehicle(title: str, desc: str, author: str) -> tuple[str, str]:
    """评估车险线索的成交意向。返回 (意向等级, 原因分析)"""
    text = f"{title} {desc}"

    # ===== 第一步：排除完全不相关 =====
    car_sale_patterns = [
        r'(上牌.*\d|行驶.*公里|实表|过户.*次|车况)',
        r'(新车.*指导价|落地价|一口价)',
        r'(配置亮点|配备|原版原漆|无事故|无瑕疵)',
        r'(支持按揭|支持检测|第三方检测|到店试驾)',
        r'(准新|闲置|转让|出售|便宜出)',
    ]
    if sum(1 for p in car_sale_patterns if re.search(p, text)) >= 2:
        return ('低', '')

    irrelevant_patterns = [
        r'^(?!.*(车险|保险|投保|保费|续保|理赔)).*(二手车|卖车|收车)',
        r'(包车|租车|大巴|婚车)',
        r'(车载|车品|车膜|贴膜|改装|装潢)',
        r'(驾照|驾校|科目|考试)',
        r'(加油站|充电桩|停车费)',
        r'(自行车|电瓶车)(?!.*保险)',
    ]
    for pattern in irrelevant_patterns:
        if re.search(pattern, text):
            return ('低', '')

    # ===== 第二步：排除销售人员/从业者帖 =====
    if _is_sales_agent(author, text):
        return ('低', '')

    # ===== 第三步：排除广告/销售推广 =====
    ad_signals = [
        r'(欢迎.*询价|欢迎.*报价|欢迎.*咨询|随时为.*服务)',
        r'(各位车主.*好|需要.*车险.*朋友|朋友们.*可以.*过来)',
        r'(海报宣传单|宣传海报)',
        r'(可报价了|报价天花板|全网最低)',
        r'(专业服务团队|靠谱最重要|专业贴心服务)',
        r'(#.*不一样的保.*从业者|#.*保险的作用)',
        r'(快来联系我|私信我车牌|发我行驶证)',
        r'(报价免费|免费报价|提前.*找我)',
        r'(⚡极速报价|限时优惠)',
        r'(早续保.*早安心|别等脱保)',
        r'(开单日|出他这单|开单)',
        r'(#.*优质的服务|#.*无额外收费)',
        r'(官方出价|官方.*正规渠道)',
        r'(川A.*川G|粤.*外地牌照)',  # 区域性广告
        r'(保费参考.*整理好|投保资料)',
        r'(趁早买保险|赶紧买保险)(?!.*[？?])',
    ]
    ad_score = sum(1 for p in ad_signals if re.search(p, text))

    # 用户主动寻找业务员（如"车险业务员在哪里？本人车险7月底即将到期"）
    user_seeking = bool(re.search(r'(本人|我的|我家).*(车险|保险)', text)) and \
                   bool(re.search(r'(到期|寻找|在哪|谁能|来个|蹲个)', text))

    if ad_score >= 1 and not user_seeking:
        return ('低', '')

    # ===== 第四步：排除科普/攻略类自媒体内容 =====
    if _is_content_creator_post(text):
        return ('低', '')

    # ===== 第五步：排除混入的非车险内容 =====
    # 医疗险/健康险/寿险推广混入车险sheet
    non_vehicle_insurance = [
        r'(医疗险|重疾险|寿险|年金险|养老险|健康险)',
        r'(糖尿病|高血压|冠心病|肾衰竭|心梗).*保险',
        r'(e生保|百万医疗|中高端医疗)',
        r'(健康告知|免健告|核保.*宽松)',
    ]
    non_vehicle_score = sum(1 for p in non_vehicle_insurance if re.search(p, text))
    if non_vehicle_score >= 1:
        # 如果同时有车险内容则保留
        if not re.search(r'(车险|车损|三者|交强|续保.*车|车.*续保)', text):
            return ('低', '')

    # ===== 第六步：空内容 =====
    if len(text.strip()) < 10:
        return ('低', '')

    # ===== 第七步：高意向判定 =====
    high_tags = []

    # 信号1：主动询价/比价（用户自己的车）
    price_inquiry = [
        r'(车险.*多少钱|多少.*车险|报个价|谁能.*报.*价)',
        r'(车险.*推荐|推荐.*车险)',
        r'(车险.*贵吗|车险.*便宜|车险.*划算|合适吗|这个价格)',
        r'(车险.*怎么选|什么时候买.*便宜)',
        r'(车险.*靠谱|车险.*报价.*靠谱|保险.*靠谱)',
        r'(有问题吗|合理吗|正常吗|性价比)',
    ]
    for p in price_inquiry:
        if re.search(p, text):
            # 确保是用户提问
            if re.search(r'[？?]', text) or re.search(r'(我|本人|自己|万能的|真心)', text):
                high_tags.append('主动询价')
                break

    # 信号2：即将到期/续保（用户自己的车）
    if re.search(r'(车险.*到期|即将到期|快到期|马上到期|要到期|月底到期)', text):
        if re.search(r'(我|我的|本人)', text) or re.search(r'[？?]', text) or \
           re.search(r'(来个|蹲个|求|谁)', text):
            high_tags.append('即将到期')
    if re.search(r'续保', text):
        # 必须是自己的续保经历/需求，而非科普
        if re.search(r'(我|我的|本人|第.*年.*续保)', text):
            # 排除从业者的"开单"日志
            if not _is_sales_agent(author, text):
                high_tags.append('即将到期')

    # 信号3：险种选择咨询（用户自己的决策）
    if re.search(r'(该买.*什么|买什么.*险|要不要买.*车损|三者.*买多少)', text):
        if re.search(r'[？?]', text):
            high_tags.append('险种咨询')
    if re.search(r'(车险.*怎么买|怎么买.*车险)', text):
        if re.search(r'[？?]', text) and not _is_content_creator_post(text):
            high_tags.append('险种咨询')

    # 信号4：理赔相关咨询（用户自己的经历）
    if re.search(r'(能不能赔|赔不赔|怎么理赔|理赔.*流程|走保险|报保险)', text):
        if re.search(r'(我|我的|本人|自己)', text):
            high_tags.append('理赔咨询')

    # 信号5：用户主动寻找业务员
    if user_seeking:
        high_tags.append('寻找业务员')

    # 信号6：用户晒自己车保价格 + 提问
    if re.search(r'(第\d年.*车险|车险.*第\d年|第.*年.*续保|第.*年.*保险)', text):
        if re.search(r'(多少|贵吗|合适吗|便宜|可以么|怎么样|高了)', text) and \
           re.search(r'[？?]', text):
            high_tags.append('价格对比')

    # 信号7：被动但明确的需求（如"车险到期差八千"、"强险忘交了"）
    if re.search(r'(忘交了|脱保了|断保了)', text):
        if re.search(r'(我|自己)', text) or not _is_sales_agent(author, text):
            high_tags.append('即将到期')

    if high_tags:
        return ('高', _generate_reason(high_tags))

    # ===== 第八步：中意向判定 =====
    medium_signals = 0

    if re.search(r'(理赔|出险|报保险|走保险)', text):
        if re.search(r'(我|我的|本人|自己)', text):
            medium_signals += 1
    if re.search(r'(避雷|踩坑|被坑|投诉)', text):
        if re.search(r'(我|本人|亲身|自己)', text):
            medium_signals += 1
    if re.search(r'(保单|保费|出险记录)', text):
        if re.search(r'[？?]', text):
            medium_signals += 1
    if re.search(r'(违规|强制|捆绑|返现|五折.*靠谱)', text):
        if re.search(r'[？?]|(我|本人)', text):
            medium_signals += 1
    if re.search(r'(刚买.*车|新车.*保险|买车.*保险)', text):
        if re.search(r'[？?]', text):
            medium_signals += 1

    if medium_signals >= 1:
        return ('中', '')

    return ('低', '')


# ============================================================
# 主流程
# ============================================================

def process_excel():
    """主处理函数"""
    print(f"[{datetime.now().strftime('%H:%M:%S')}] 开始处理...")

    wb = openpyxl.load_workbook(INPUT_FILE)

    # 样式
    header_font = Font(name='微软雅黑', bold=True, size=11, color='FFFFFF')
    header_fill = PatternFill(start_color='2F5496', end_color='2F5496', fill_type='solid')
    header_align = Alignment(horizontal='center', vertical='center', wrap_text=True)

    high_fill = PatternFill(start_color='C6EFCE', end_color='C6EFCE', fill_type='solid')
    high_font = Font(name='微软雅黑', bold=True, color='006100')
    medium_fill = PatternFill(start_color='FFEB9C', end_color='FFEB9C', fill_type='solid')
    medium_font = Font(name='微软雅黑', bold=True, color='9C6500')
    low_fill = PatternFill(start_color='FFC7CE', end_color='FFC7CE', fill_type='solid')
    low_font = Font(name='微软雅黑', color='9C0006')

    reason_font = Font(name='微软雅黑', size=10)
    reason_align = Alignment(vertical='center', wrap_text=True)

    thin_border = Border(
        left=Side(style='thin'), right=Side(style='thin'),
        top=Side(style='thin'), bottom=Side(style='thin')
    )

    stats = {}

    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        max_col = ws.max_column
        intent_col = max_col + 1
        reason_col = max_col + 2

        print(f"\n处理 Sheet: {sheet_name} (共 {ws.max_row - 1} 条数据)")

        for col, label in [(intent_col, '成交意向评估'), (reason_col, '原因分析')]:
            cell = ws.cell(row=1, column=col, value=label)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
            cell.border = thin_border

        ws.column_dimensions[openpyxl.utils.get_column_letter(intent_col)].width = 15
        ws.column_dimensions[openpyxl.utils.get_column_letter(reason_col)].width = 50

        sheet_stats = {'高': 0, '中': 0, '低': 0}
        evaluate_func = evaluate_vehicle if sheet_name == '车' else evaluate_non_vehicle

        for row_idx in range(2, ws.max_row + 1):
            author = str(ws.cell(row=row_idx, column=5).value or '')
            title = str(ws.cell(row=row_idx, column=7).value or '')
            desc = str(ws.cell(row=row_idx, column=8).value or '')

            intent, reason = evaluate_func(title, desc, author)

            intent_cell = ws.cell(row=row_idx, column=intent_col, value=intent)
            intent_cell.alignment = Alignment(horizontal='center', vertical='center')
            intent_cell.border = thin_border

            if intent == '高':
                intent_cell.fill = high_fill
                intent_cell.font = high_font
            elif intent == '中':
                intent_cell.fill = medium_fill
                intent_cell.font = medium_font
            else:
                intent_cell.fill = low_fill
                intent_cell.font = low_font

            reason_cell = ws.cell(row=row_idx, column=reason_col, value=reason if reason else '')
            reason_cell.font = reason_font
            reason_cell.alignment = reason_align
            reason_cell.border = thin_border
            if intent == '高':
                reason_cell.fill = PatternFill(start_color='E2EFDA', end_color='E2EFDA', fill_type='solid')

            sheet_stats[intent] += 1

            if row_idx % 100 == 0:
                print(f"  已处理 {row_idx - 1}/{ws.max_row - 1} 条...")

        stats[sheet_name] = sheet_stats
        total = ws.max_row - 1
        print(f"  完成! 高:{sheet_stats['高']} 中:{sheet_stats['中']} 低:{sheet_stats['低']} (共{total}条)")

    wb.save(OUTPUT_FILE)
    print(f"\n[{datetime.now().strftime('%H:%M:%S')}] 已保存到: {OUTPUT_FILE}")

    print("\n" + "=" * 50)
    print("评估结果汇总")
    print("=" * 50)
    for sheet_name, s in stats.items():
        total = sum(s.values())
        print(f"\n【{sheet_name}】共 {total} 条")
        print(f"  ● 高意向: {s['高']} 条 ({s['高']/total*100:.1f}%)")
        print(f"  ● 中意向: {s['中']} 条 ({s['中']/total*100:.1f}%)")
        print(f"  ● 低意向: {s['低']} 条 ({s['低']/total*100:.1f}%)")


if __name__ == '__main__':
    process_excel()
