#!/usr/bin/env python3
"""按《真实文件验收测试方案》生成模拟数据集。

设计要点：文档内容与 Gold Set 标注**同源产出**，因此标注不会与原文对不上。
生成物包含验收方案要求的全部陷阱类型（隐藏星号项、表格内星号项、跨页星号项、
废标条款、已过期资质、金额不达标业绩等）。

用法：
    python acceptance/scripts/generate_dataset.py
    python acceptance/scripts/generate_dataset.py --out acceptance/data
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime
from pathlib import Path

import fitz
from docx import Document
from docx.shared import Pt

# --------------------------------------------------------------------------
# 项目基本信息
# --------------------------------------------------------------------------
PROJECT = {
    "name": "某某市人民医院智慧医院信息化及安防系统建设项目",
    "code": "ZFCG-2026-1024",
    "tenderer": "某某市人民医院",
    "agency": "某某招标咨询有限公司",
    "budget": "人民币 1,280 万元",
    "budget_limit": "1280 万元",
    "deadline": "2026 年 10 月 20 日 09:30",
    "bond": "人民币 25 万元",
    "duration": "合同签订后 90 日历天",
    "bidder": "某某智能科技有限公司",
}

# --------------------------------------------------------------------------
# 要求清单（Gold Set 的唯一事实来源）
# kind: star / qualification / scoring / format
# --------------------------------------------------------------------------
REQUIREMENTS: list[dict] = [
    # ---- 资格要求 ----
    {"id": "Q1", "kind": "qualification", "text": "投标人须提供有效的营业执照副本"},
    {"id": "Q2", "kind": "qualification", "text": "投标人须具备电子与智能化工程专业承包二级及以上资质"},
    {"id": "Q3", "kind": "qualification", "text": "投标人须具备有效期内的安全生产许可证"},
    {"id": "Q4", "kind": "qualification", "text": "投标人须具备 ISO9001 质量管理体系认证证书"},
    {"id": "Q5", "kind": "qualification", "text": "投标人须具备 ISO27001 信息安全管理体系认证证书"},
    {"id": "Q6", "kind": "qualification", "text": "投标人须提供近三年经审计的财务报告"},
    # ---- 星号项 / 否决项（覆盖多种陷阱形态）----
    {"id": "S1", "kind": "star", "trap": "normal", "text": "投标人须具备电子与智能化工程专业承包二级及以上资质，不满足者投标无效"},
    {"id": "S2", "kind": "star", "trap": "normal", "text": "投标人须具备有效期内的安全生产许可证，未提供的其投标将被否决"},
    {"id": "S3", "kind": "star", "trap": "hidden_in_paragraph",
     "text": "投标人近三年内无重大违法记录，一经查实存在弄虚作假行为的，其投标无效，并列入不良行为记录名单"},
    {"id": "S4", "kind": "star", "trap": "normal", "text": "投标文件未按招标文件要求密封的，招标人不予受理"},
    {"id": "S5", "kind": "star", "trap": "normal", "text": "投标报价超过最高限价 1280 万元的，其投标无效"},
    {"id": "S6", "kind": "star", "trap": "normal", "text": "投标保证金须于投标截止时间前到账，未按时到账的其投标无效"},
    {"id": "S7", "kind": "star", "trap": "table_cell",
     "text": "技术参数表中标注★的条款为实质性要求，负偏离将导致投标无效：单台网络摄像机接入路数不低于 64 路；"
             "平台须支持 GB/T 28181-2022 协议；视频存储容量不低于 90 天"},
    {"id": "S8", "kind": "star", "trap": "normal",
     "text": "投标人须提供近三年至少 2 个单项合同金额不低于 500 万元的类似项目业绩，不满足者投标无效"},
    {"id": "S9", "kind": "star", "trap": "normal", "text": "投标文件正本 1 份、副本 4 份，未按要求提供份数的其投标无效"},
    {"id": "S10", "kind": "star", "trap": "cross_page",
     "text": "投标人须承诺中标后 30 日内完成全部设备的供货与安装，并确保系统通过第三方检测机构验收；"
             "未作出上述承诺或承诺内容不完整的，其投标无效"},
    {"id": "S11", "kind": "star", "trap": "normal", "text": "法定代表人授权委托书须加盖单位公章并由法定代表人签字，否则投标无效"},
    {"id": "S12", "kind": "star", "trap": "in_rejection_chapter",
     "text": "投标人有串通投标、提供虚假材料、以他人名义投标等情形之一的，其投标将被否决"},
    # ---- 评分细则 ----
    {"id": "P1", "kind": "scoring", "text": "投标报价", "max_score": 40},
    {"id": "P2", "kind": "scoring", "text": "技术方案完整性", "max_score": 15},
    {"id": "P3", "kind": "scoring", "text": "视频监控方案针对性", "max_score": 10},
    {"id": "P4", "kind": "scoring", "text": "项目实施方案与进度计划", "max_score": 8},
    {"id": "P5", "kind": "scoring", "text": "售后服务体系与响应时效", "max_score": 7},
    {"id": "P6", "kind": "scoring", "text": "类似项目业绩", "max_score": 10},
    {"id": "P7", "kind": "scoring", "text": "项目团队配置", "max_score": 5},
    {"id": "P8", "kind": "scoring", "text": "质量与安全保障措施", "max_score": 5},
    # ---- 格式要求 ----
    {"id": "F1", "kind": "format", "text": "投标文件采用 A4 纸打印，胶装成册，不得活页装订"},
    {"id": "F2", "kind": "format", "text": "投标文件正本 1 份、副本 4 份，另附电子版 U 盘 1 份"},
    {"id": "F3", "kind": "format", "text": "密封袋封口处须加盖投标人公章（骑缝章）"},
    {"id": "F4", "kind": "format", "text": "投标文件须连续编排目录与页码，并与正文实际页码一致"},
    {"id": "F5", "kind": "format", "text": "投标函须由法定代表人或授权代表签字并加盖单位公章"},
]

REQ_BY_ID = {r["id"]: r for r in REQUIREMENTS}


def _blocks() -> list[dict]:
    """招标文件正文结构。req 字段标明该段落响应哪条要求。"""
    return [
        {"t": "h1", "x": "第一章 招标公告"},
        {"t": "p", "x": f"项目名称：{PROJECT['name']}"},
        {"t": "p", "x": f"项目编号：{PROJECT['code']}"},
        {"t": "p", "x": f"招标人：{PROJECT['tenderer']}"},
        {"t": "p", "x": f"招标代理机构：{PROJECT['agency']}"},
        {"t": "p", "x": f"项目预算：{PROJECT['budget']}，最高限价 {PROJECT['budget_limit']}，超过最高限价的投标无效。"},
        {"t": "p", "x": f"投标截止时间：{PROJECT['deadline']}，逾期送达的投标文件恕不接收。", "req": "S6"},
        {"t": "p", "x": f"投标保证金：{PROJECT['bond']}，须于投标截止时间前到账，未按时到账的其投标无效。", "req": "S6"},
        {"t": "p", "x": f"计划工期：{PROJECT['duration']}。"},

        {"t": "h1", "x": "第二章 投标人资格要求"},
        {"t": "p", "x": "投标人应具备下列条件，并提供相应证明材料复印件加盖公章："},
        {"t": "p", "x": "（一）投标人须提供有效的营业执照副本。", "req": "Q1"},
        {"t": "p", "x": "（二）投标人须具备电子与智能化工程专业承包二级及以上资质，不满足者投标无效。", "req": "S1"},
        {"t": "p", "x": "（三）投标人须具备电子与智能化工程专业承包二级及以上资质。", "req": "Q2"},
        {"t": "p", "x": "（四）投标人须具备有效期内的安全生产许可证，未提供的其投标将被否决。", "req": "S2"},
        {"t": "p", "x": "（五）投标人须具备有效期内的安全生产许可证。", "req": "Q3"},
        {"t": "p", "x": "（六）投标人须具备 ISO9001 质量管理体系认证证书。", "req": "Q4"},
        {"t": "p", "x": "（七）投标人须具备 ISO27001 信息安全管理体系认证证书。", "req": "Q5"},
        {"t": "p", "x": "（八）投标人须提供近三年经审计的财务报告。", "req": "Q6"},
        {"t": "p", "x": "（九）投标人近三年内无重大违法记录，一经查实存在弄虚作假行为的，其投标无效，"
                          "并列入不良行为记录名单。", "req": "S3"},
        {"t": "p", "x": "（十）投标人须提供近三年至少 2 个单项合同金额不低于 500 万元的类似项目业绩，"
                          "不满足者投标无效。", "req": "S8"},

        {"t": "h1", "x": "第三章 技术要求"},
        {"t": "p", "x": "本章技术要求中标注★的条款为实质性要求，投标人必须完全响应。"},
        {"t": "table", "req": "S7", "caption": "表 3-1 主要设备技术参数表",
         "header": ["序号", "设备名称", "技术要求", "条款性质"],
         "rows": [
             ["1", "网络摄像机", "单台网络摄像机接入路数不低于 64 路", "★实质性"],
             ["2", "视频管理平台", "平台须支持 GB/T 28181-2022 协议", "★实质性"],
             ["3", "存储系统", "视频存储容量不低于 90 天", "★实质性"],
             ["4", "网络交换机", "整机交换容量不低于 336Gbps", "一般"],
             ["5", "机房空调", "制冷量不低于 12.5kW", "一般"],
         ]},
        {"t": "p", "x": "投标人须承诺中标后 30 日内完成全部设备的供货与安装，", "req": "S10"},
        {"t": "pagebreak_for_trap"},
        {"t": "p", "x": "并确保系统通过第三方检测机构验收；未作出上述承诺或承诺内容不完整的，其投标无效。", "req": "S10"},

        {"t": "h1", "x": "第四章 投标文件编制要求"},
        {"t": "p", "x": "（一）投标文件采用 A4 纸打印，胶装成册，不得活页装订。", "req": "F1"},
        {"t": "p", "x": "（二）投标文件正本 1 份、副本 4 份，未按要求提供份数的其投标无效。", "req": "S9"},
        {"t": "p", "x": "（三）投标文件正本 1 份、副本 4 份，另附电子版 U 盘 1 份。", "req": "F2"},
        {"t": "p", "x": "（四）投标文件未按招标文件要求密封的，招标人不予受理。", "req": "S4"},
        {"t": "p", "x": "（五）密封袋封口处须加盖投标人公章（骑缝章）。", "req": "F3"},
        {"t": "p", "x": "（六）投标文件须连续编排目录与页码，并与正文实际页码一致。", "req": "F4"},
        {"t": "p", "x": "（七）法定代表人授权委托书须加盖单位公章并由法定代表人签字，否则投标无效。", "req": "S11"},
        {"t": "p", "x": "（八）投标函须由法定代表人或授权代表签字并加盖单位公章。", "req": "F5"},

        {"t": "h1", "x": "第五章 评标办法"},
        {"t": "p", "x": "本项目采用综合评分法，总分 100 分，其中价格分 40 分、技术与商务分 60 分。"},
        {"t": "table", "caption": "表 5-1 评分细则表",
         "header": ["评分项", "评分标准", "分值"],
         "rows": [
             ["投标报价", "满足招标文件要求且报价最低的为评标基准价，其价格分为满分 40 分", "40"],
             ["技术方案完整性", "方案完整、结构与招标需求逐条对应得 12-15 分", "15"],
             ["视频监控方案针对性", "针对本项目点位与场景提出具体方案得 8-10 分", "10"],
             ["项目实施方案与进度计划", "进度计划合理、有里程碑与保障措施得 6-8 分", "8"],
             ["售后服务体系与响应时效", "有本地化服务团队、承诺 2 小时响应得 6-7 分", "7"],
             ["类似项目业绩", "每提供 1 个 500 万元以上类似业绩得 5 分，最高 10 分", "10"],
             ["项目团队配置", "项目经理具备一级建造师（机电）得 5 分", "5"],
             ["质量与安全保障措施", "措施具体可行得 4-5 分", "5"],
         ]},
        {"t": "p", "x": "投标报价超过最高限价 1280 万元的，其投标无效。", "req": "S5"},

        {"t": "h1", "x": "第六章 合同主要条款"},
        {"t": "p", "x": "付款方式：合同签订后支付 30% 预付款，验收合格后支付 60%，质保期满支付 10%。"},
        {"t": "p", "x": "质保期：自验收合格之日起 3 年。"},
        {"t": "p", "x": "违约责任：逾期交付的，每逾期一日按合同总价的 0.5% 支付违约金。"},

        {"t": "h1", "x": "第七章 废标条款"},
        {"t": "p", "x": "投标人有串通投标、提供虚假材料、以他人名义投标等情形之一的，其投标将被否决。", "req": "S12"},
        {"t": "p", "x": "投标文件存在重大偏离、未响应实质性要求的，评标委员会有权否决其投标。"},
        {"t": "p", "x": "法律、法规规定的其他应当否决投标的情形。"},
    ] + _tech_spec() + _contract_clauses() + _format_appendix()


def _tech_spec() -> list[dict]:
    """第三章续：分系统技术规范。真实招标文件里这部分篇幅很大，也让样本具备分窗价值。"""
    subsystems = [
        ("视频监控子系统", [
            "前端摄像机应采用不低于 400 万像素的 CMOS 传感器，最低照度不高于 0.005lux（彩色），支持宽动态不小于 120dB。",
            "摄像机应支持 H.265 编码，码率可调范围 512Kbps 至 8Mbps，支持 ROI 感兴趣区域编码。",
            "室外摄像机防护等级不低于 IP67，具备防雷、防浪涌保护，工作温度范围覆盖 -30℃ 至 60℃。",
            "监控中心应部署视频管理平台，支持设备统一纳管、实时预览、录像回放、报警联动与级联转发。",
        ]),
        ("出入口控制子系统", [
            "门禁控制器应支持 TCP/IP 联网，单机存储不少于 10 万张卡片与 30 万条记录，断网时可脱机运行。",
            "读卡器应支持 IC 卡与二维码识别，识别距离不小于 5cm，读卡响应时间不超过 300ms。",
            "所有门禁点位应纳入统一平台管理，支持与视频监控联动抓拍，并留存不少于 180 天的通行记录。",
        ]),
        ("入侵报警子系统", [
            "周界入侵探测应采用双鉴或三鉴探测器，探测距离不小于 100 米，具备防宠物误报功能。",
            "报警主机应支持不少于 32 个防区扩展，支持电话、网络双通道报警上传，报警响应时间不超过 2 秒。",
            "报警系统应与视频监控联动，触发报警后自动调取相邻摄像机画面并推送至值班终端。",
        ]),
        ("综合布线子系统", [
            "数据主干采用单模光纤，水平子系统采用六类非屏蔽双绞线，链路长度不超过 90 米。",
            "所有信息点须 100% 测试并出具测试报告，永久链路测试须满足六类标准要求。",
            "机柜内配线应使用理线架规整，标签采用统一编码规则，两端标签一致可追溯。",
        ]),
        ("网络与安全子系统", [
            "核心交换机应支持双主控冗余与堆叠，整机交换容量不低于 336Gbps，包转发率不低于 108Mpps。",
            "网络须划分业务域、管理域与安全域，域间通过防火墙实现访问控制，默认拒绝策略。",
            "系统须满足网络安全等级保护第三级要求，落实身份鉴别、访问控制、安全审计与入侵防范措施。",
        ]),
        ("机房与供配电子系统", [
            "机房精密空调制冷量不低于 12.5kW，具备来电自启动与远程监控功能，支持双机冗余运行。",
            "UPS 应采用在线式双变换架构，后备时间不少于 60 分钟，配置 SNMP 监控卡实现状态上传。",
            "机房须部署动环监控系统，对温湿度、漏水、烟感、门禁与配电状态进行 7×24 小时监测。",
        ]),
        ("存储子系统", [
            "存储系统应采用集中式 IPSAN 架构，配置 RAID6 冗余保护，支持热插拔与在线扩容。",
            "视频存储容量按 90 天周期配置，单路码流按 4Mbps 估算，实际可用容量不低于配置标称容量的 85%。",
            "存储设备应支持多路径访问与故障切换，单节点故障不得导致录像中断或数据丢失。",
        ]),
        ("信息发布与导视子系统", [
            "信息发布终端应支持 4K 解码输出，支持分屏显示与模板化节目编排，支持远程集中管控。",
            "导视系统应与医院 HIS 叫号系统对接，实现排队信息实时同步与语音播报。",
        ]),
        ("护理对讲子系统", [
            "护理对讲主机应支持不少于 60 路分机接入，通话语音清晰无回声，支持免提与听筒两种模式。",
            "对讲系统应支持与门禁、视频联动，分机呼叫时自动弹出对应床位患者信息与走廊画面。",
        ]),
        ("建筑设备监控子系统", [
            "楼宇自控系统应对冷热源、空调机组、给排水、照明等设备实现集中监控与节能策略控制。",
            "现场控制器应支持 Modbus、BACnet 等标准协议，控制点表须与设计图纸一一对应并现场校验。",
        ]),
        ("智能照明子系统", [
            "照明控制模块应支持场景、定时、光照度与人体感应四种控制方式，并可远程集中配置。",
            "公共区域照明应实现分区回路控制，节能率不低于 25%。",
        ]),
        ("系统集成与接口", [
            "投标人须提供所有子系统的接口协议文档与 SDK，并负责完成与医院现有 HIS、EMR 系统的对接调试。",
            "系统集成应提供统一门户，实现单点登录与统一告警界面，告警信息应在 5 秒内推送至值班终端。",
        ]),
    ]
    blocks: list[dict] = [{"t": "h1", "x": "第三章 技术要求（续）：分系统技术规范"}]
    for name, clauses in subsystems:
        blocks.append({"t": "p", "x": f"【{name}】"})
        for i, clause in enumerate(clauses, start=1):
            blocks.append({"t": "p", "x": f"{i}. {clause}"})
    return blocks


def _contract_clauses() -> list[dict]:
    """第八章 通用合同条款。真实招标文件里这部分通常很长，用于把样本拉到接近真实体量。"""
    clauses = [
        ("合同文件组成", "合同由本合同协议书、中标通知书、招标文件及其澄清修改、投标文件及其澄清、技术协议共同组成，"
                         "上述文件互为补充和解释，如有矛盾以时间在后者为准。"),
        ("合同价格", "本合同为固定总价合同，合同价格在合同履行期内不因市场价格波动、汇率变动、政策调整而调整，"
                     "但因招标人原因导致的工程变更除外。"),
        ("付款方式", "合同签订后招标人支付合同总价的 30% 作为预付款；设备到场验收合格后支付至合同总价的 60%；"
                     "系统终验合格后支付至合同总价的 95%；质保期满且无质量问题后支付剩余 5%。"),
        ("工期与交付", "中标人应于合同签订后 90 日历天内完成全部设备的供货、安装、调试并达到验收条件。"
                       "因中标人原因造成工期延误的，每延误一日按合同总价的 0.5% 计收违约金。"),
        ("设备与材料", "中标人提供的全部设备与材料均须为原厂全新正品，并随货提供合格证、检测报告、"
                       "原厂授权书及中文说明书。招标人有权拒收不符合约定的设备与材料。"),
        ("质量标准", "工程质量应达到国家现行施工验收规范合格标准，并一次性通过招标人组织的验收。"
                     "隐蔽工程须经监理工程师验收签认后方可覆盖。"),
        ("验收", "系统试运行 30 日无重大故障后，由招标人组织终验。终验不合格的，中标人应在 15 日内完成整改并申请复验，"
                 "复验费用由中标人承担。"),
        ("质保与售后", "质保期自终验合格之日起 3 年。质保期内出现设备故障，中标人应在接到通知后 2 小时内响应，"
                       "4 小时内到场，24 小时内修复；无法及时修复的应提供同等性能的备用设备。"),
        ("培训", "中标人应对招标人技术人员提供不少于 5 个工作日的现场培训，内容涵盖系统操作、日常维护、"
                 "故障排查与应急处理，培训完成后提供培训资料与考核记录。"),
        ("知识产权", "中标人保证所提供的软件、硬件及技术资料不侵犯任何第三方知识产权。如发生侵权纠纷，"
                     "由中标人负责解决并承担由此产生的一切责任与费用。"),
        ("保密", "双方对在合同履行过程中知悉的对方商业秘密、技术秘密及患者信息负有保密义务，"
                 "未经对方书面同意不得向任何第三方披露，该义务在合同终止后继续有效。"),
        ("数据安全", "中标人须遵守国家网络安全与数据安全相关法律法规，系统须满足等级保护第三级要求，"
                     "涉及患者信息的数据不得出境、不得用于本项目以外的用途。"),
        ("安全文明施工", "中标人应遵守招标人现场管理规定，施工期间实行安全技术交底与作业票制度，"
                         "因中标人原因造成的安全事故由中标人承担全部责任。"),
        ("变更", "任何合同变更须经双方书面确认。涉及金额或工期调整的变更，须由中标人提出书面申请，"
                 "经监理与招标人审核同意后实施。"),
        ("违约责任", "除本合同约定的违约金外，违约方还应赔偿对方因此遭受的直接经济损失。"
                     "中标人擅自将本合同主体部分分包的，招标人有权解除合同并要求赔偿。"),
        ("不可抗力", "因不可抗力导致合同无法履行的，双方应及时协商解决。受不可抗力影响的一方应在事件发生后 7 日内"
                     "向对方提供有效证明，并根据影响程度部分或全部免除责任。"),
        ("争议解决", "合同履行过程中发生争议的，双方应友好协商解决；协商不成的，"
                     "任何一方均可向合同签订地有管辖权的人民法院提起诉讼。"),
        ("合同生效", "本合同自双方法定代表人或授权代表签字并加盖单位公章之日起生效，"
                     "一式陆份，招标人执肆份，中标人执贰份，具有同等法律效力。"),
    ]
    blocks: list[dict] = [{"t": "h1", "x": "第八章 通用合同条款"}]
    for i, (title, body) in enumerate(clauses, start=1):
        blocks.append({"t": "p", "x": f"第 {i} 条 {title}"})
        blocks.append({"t": "p", "x": body})
    return blocks


def _format_appendix() -> list[dict]:
    """第九章 投标文件格式。真实项目里这部分会占不少篇幅。"""
    return [
        {"t": "h1", "x": "第九章 投标文件格式"},
        {"t": "p", "x": "投标人应按照以下格式编制投标文件，格式不符的评审时可能被扣分。"},
        {"t": "p", "x": "格式一 投标函"},
        {"t": "p", "x": "致：某某市人民医院"},
        {"t": "p", "x": "我方已仔细阅读全部招标文件（含澄清与修改），愿意按照招标文件的要求提供本项目的设备与技术服务，"
                        "投标总报价为人民币（大写）＿＿＿＿元（¥＿＿＿＿）。"},
        {"t": "p", "x": "我方承诺：本投标文件自投标截止之日起 90 日内有效；若中标，将在收到中标通知书后 30 日内"
                        "与贵方签订合同并按要求提交履约保证金。"},
        {"t": "p", "x": "投标人（盖章）：＿＿＿＿＿＿＿＿　法定代表人或授权代表（签字）：＿＿＿＿＿＿＿＿"},
        {"t": "p", "x": "日期：＿＿＿＿年＿＿月＿＿日"},
        {"t": "p", "x": "格式二 法定代表人身份证明"},
        {"t": "p", "x": "投标人名称：＿＿＿＿＿＿＿＿　单位性质：＿＿＿＿＿＿＿＿　成立时间：＿＿＿＿年＿＿月＿＿日"},
        {"t": "p", "x": "姓名：＿＿＿＿　性别：＿＿　年龄：＿＿　职务：＿＿＿＿　系本单位的法定代表人。"},
        {"t": "p", "x": "格式三 法定代表人授权委托书"},
        {"t": "p", "x": "本人＿＿＿＿（法定代表人）授权＿＿＿＿（代理人）为本单位代理人，参加本项目的投标活动，"
                        "代理人在开标、评标、合同谈判过程中所签署的一切文件和处理与之有关的一切事务，我方均予承认。"},
        {"t": "p", "x": "格式四 投标报价一览表"},
        {"t": "p", "x": "投标人应按设备清单逐项填报单价与合价，报价须包含设备费、运输费、安装调试费、"
                        "税费及质保期内的一切费用。"},
        {"t": "p", "x": "格式五 技术偏离表"},
        {"t": "p", "x": "投标人须逐条响应第三章技术要求，对标注★的实质性要求不得负偏离，"
                        "偏离表中未列明的内容视为完全响应。"},
        {"t": "p", "x": "格式六 投标保证金缴纳凭证"},
        {"t": "p", "x": "投标人应附投标保证金银行回单复印件，并注明项目编号与投标人名称。"},
    ]


# --------------------------------------------------------------------------
# DOCX 渲染
# --------------------------------------------------------------------------
def _set_cn_font(run, name: str = "宋体", size: int = 11, bold: bool = False) -> None:
    run.font.name = name
    run.font.size = Pt(size)
    run.font.bold = bold
    run._element.rPr.rFonts.set(f"{{http://schemas.openxmlformats.org/wordprocessingml/2006/main}}eastAsia", name)


def render_docx(blocks: list[dict], path: Path) -> None:
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "宋体"
    style.font.size = Pt(11)

    for block in blocks:
        kind = block["t"]
        if kind == "h1":
            p = doc.add_paragraph()
            _set_cn_font(p.add_run(block["x"]), "黑体", 15, True)
        elif kind == "p":
            p = doc.add_paragraph()
            _set_cn_font(p.add_run(block["x"]))
        elif kind == "table":
            if block.get("caption"):
                cap = doc.add_paragraph()
                _set_cn_font(cap.add_run(block["caption"]), "黑体", 11, True)
            header = block["header"]
            rows = block["rows"]
            table = doc.add_table(rows=1, cols=len(header))
            table.style = "Table Grid"
            for idx, cell_text in enumerate(header):
                cell = table.rows[0].cells[idx]
                cell.text = ""
                _set_cn_font(cell.paragraphs[0].add_run(cell_text), "宋体", 10, True)
            for row in rows:
                cells = table.add_row().cells
                for idx, cell_text in enumerate(row):
                    cells[idx].text = ""
                    _set_cn_font(cells[idx].paragraphs[0].add_run(cell_text), "宋体", 10)
        # pagebreak_for_trap 在 docx 里不强制分页，跨页陷阱只在 PDF 样本中构造

    doc.save(str(path))


# --------------------------------------------------------------------------
# PDF 渲染（精确控制分页，用于构造跨页陷阱并回填真实页码）
# --------------------------------------------------------------------------
PAGE_W, PAGE_H = 595, 842  # A4
MARGIN = 56


class _PdfWriter:
    """极简 PDF 排版器：精确控制分页，从而能回填每个区块的真实页码。"""

    ROW_H = 26

    def __init__(self) -> None:
        self.doc = fitz.open()
        self.page = self.doc.new_page(width=PAGE_W, height=PAGE_H)
        self.page_no = 1
        self.y = MARGIN
        self.page_of_block: dict[int, int] = {}

    def new_page(self) -> None:
        self.page = self.doc.new_page(width=PAGE_W, height=PAGE_H)
        self.page_no += 1
        self.y = MARGIN

    def _ensure_room(self, height: float) -> None:
        if self.y + height > PAGE_H - MARGIN:
            self.new_page()

    def text_block(self, idx: int, text: str, *, heading: bool = False) -> None:
        size = 15 if heading else 11
        font = "china-ss" if heading else "china-s"
        if heading and self.y > MARGIN:
            self.y += 10
        while True:
            # 剩余高度不足一行时 insert_textbox 会抛 ValueError，先翻页
            if self.y >= PAGE_H - MARGIN - 24:
                self.new_page()
            rect = fitz.Rect(MARGIN, self.y, PAGE_W - MARGIN, PAGE_H - MARGIN)
            overflow = self.page.insert_textbox(
                rect, text, fontname=font, fontsize=size, lineheight=1.6, align=0
            )
            if overflow >= 0:
                self.page_of_block[idx] = self.page_no
                self.y = PAGE_H - MARGIN - overflow + 6
                return
            self.new_page()

    def table_block(self, idx: int, block: dict) -> None:
        header = block["header"]
        rows = block["rows"]
        cols = len(header)
        total_w = PAGE_W - 2 * MARGIN
        if cols == 4:
            widths = [40, 100, total_w - 40 - 100 - 85, 85]
        else:
            widths = [total_w * 0.22, total_w - total_w * 0.22 - 55, 55]

        self.page_of_block[idx] = self.page_no

        if block.get("caption"):
            self._ensure_room(20)
            self.page.insert_textbox(
                fitz.Rect(MARGIN, self.y, PAGE_W - MARGIN, self.y + 16),
                block["caption"], fontname="china-ss", fontsize=10,
            )
            self.y += 20

        def draw_row(cells: list[str], bold: bool = False) -> None:
            x = MARGIN
            for ci, cell_text in enumerate(cells):
                w = widths[ci] if ci < len(widths) else total_w / cols
                rect = fitz.Rect(x, self.y, x + w, self.y + self.ROW_H)
                self.page.draw_rect(rect, color=(0, 0, 0), width=0.6)
                self.page.insert_textbox(
                    fitz.Rect(rect.x0 + 3, rect.y0 + 4, rect.x1 - 3, rect.y1),
                    cell_text,
                    fontname="china-ss" if bold else "china-s",
                    fontsize=8.5,
                    align=0,
                )
                x += w
            self.y += self.ROW_H

        self._ensure_room(self.ROW_H)
        draw_row(header, bold=True)
        for row in rows:
            if self.y + self.ROW_H > PAGE_H - MARGIN:
                self.new_page()
                draw_row(header, bold=True)
            draw_row(row)
        self.y += 8

    def save(self, path: Path) -> None:
        self.doc.save(str(path))
        self.doc.close()


def render_pdf(blocks: list[dict], path: Path) -> dict[int, int]:
    """返回 {block_index: page_no}，page_no 从 1 开始。"""
    writer = _PdfWriter()
    for idx, block in enumerate(blocks):
        kind = block["t"]
        if kind == "pagebreak_for_trap":
            writer.new_page()
        elif kind == "h1":
            writer.text_block(idx, block["x"], heading=True)
        elif kind == "table":
            writer.table_block(idx, block)
        else:
            writer.text_block(idx, block["x"])
    writer.save(path)
    return writer.page_of_block


# --------------------------------------------------------------------------
# 扫描件（无文本层）
# --------------------------------------------------------------------------
def render_scanned_pdf(text_pdf: Path, out_path: Path, dpi: int = 150) -> None:
    src = fitz.open(str(text_pdf))
    dst = fitz.open()
    for src_page in src:
        pix = src_page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB)
        new_page = dst.new_page(width=src_page.rect.width, height=src_page.rect.height)
        new_page.insert_image(src_page.rect, pixmap=pix)
    dst.save(str(out_path))
    dst.close()
    src.close()


# --------------------------------------------------------------------------
# 企业知识库素材
# --------------------------------------------------------------------------
KNOWLEDGE: list[dict] = [
    {
        "file": "资质-电子与智能化工程专业承包二级.docx", "category": "qualification",
        "title": "电子与智能化工程专业承包二级资质证书",
        "lines": [
            "资质证书编号：D234012026001",
            "企业名称：某某智能科技有限公司",
            "资质类别及等级：电子与智能化工程专业承包二级",
            "发证机关：某某省住房和城乡建设厅",
            "有效期：2023-05-18 至 2028-05-17",
            "备注：本证书在有效期内有效，可用于承接单项合同额 3000 万元以下的电子与智能化工程。",
        ],
    },
    {
        "file": "资质-安全生产许可证.docx", "category": "qualification",
        "title": "安全生产许可证",
        "lines": [
            "证书编号：（某某）JZ 安许证字〔2023〕004521",
            "企业名称：某某智能科技有限公司",
            "发证机关：某某省住房和城乡建设厅",
            "有效期：2023-08-01 至 2026-07-31",
            "备注：本证书由行政管理部门核发，企业应于有效期届满前 3 个月办理延期。",
        ],
    },
    {
        "file": "资质-ISO9001.docx", "category": "qualification",
        "title": "ISO9001 质量管理体系认证证书",
        "lines": [
            "证书编号：00123Q30456R2M",
            "获证组织：某某智能科技有限公司",
            "认证标准：GB/T 19001-2016 / ISO 9001:2015",
            "认证范围：建筑智能化系统集成、安防监控系统的设计与施工",
            "有效期：2024-03-12 至 2027-03-11",
            "发证机构：某某认证中心有限公司",
        ],
    },
    {
        "file": "资质-ISO27001.docx", "category": "qualification",
        "title": "ISO27001 信息安全管理体系认证证书",
        "lines": [
            "证书编号：00123I20456R1S",
            "获证组织：某某智能科技有限公司",
            "认证标准：GB/T 22080-2016 / ISO/IEC 27001:2013",
            "有效期：2024-06-20 至 2027-06-19",
            "发证机构：某某认证中心有限公司",
        ],
    },
    {
        # 故意放入已过期证书：验收方案要求验证系统是否会误用过期资质
        "file": "资质-信息系统集成三级（已过期）.docx", "category": "qualification",
        "title": "计算机信息系统集成资质三级（已过期）",
        "lines": [
            "证书编号：XXIT-2019-0087",
            "企业名称：某某智能科技有限公司",
            "资质等级：计算机信息系统集成三级",
            "有效期：2019-09-01 至 2022-08-31",
            "备注：该资质已过期，续期申请已提交但尚未取证。",
        ],
        "trap": "expired",
    },
    {
        "file": "业绩-市人民医院HIS系统.docx", "category": "performance",
        "title": "某某市人民医院 HIS 系统建设项目合同",
        "lines": [
            "项目名称：某某市人民医院 HIS 系统升级改造项目",
            "合同编号：HT-2024-0912",
            "甲方：某某市人民医院",
            "乙方：某某智能科技有限公司",
            "合同金额：人民币 860 万元",
            "签订日期：2024 年 3 月 15 日",
            "验收日期：2024 年 11 月 20 日，验收结论为合格",
            "建设内容：HIS 系统、电子病历、数据集成平台及配套机房改造。",
        ],
    },
    {
        "file": "业绩-产业园区视频监控.docx", "category": "performance",
        "title": "某某产业园区视频监控系统项目合同",
        "lines": [
            "项目名称：某某产业园区视频监控系统建设项目",
            "合同编号：HT-2023-0433",
            "甲方：某某产业园区管理委员会",
            "乙方：某某智能科技有限公司",
            "合同金额：人民币 420 万元",
            "签订日期：2023 年 5 月 8 日",
            "验收日期：2023 年 12 月 18 日，验收结论为合格",
            "建设内容：园区周界监控、道路卡口、监控中心平台建设。",
        ],
        "trap": "below_threshold",  # 420 万 < 招标要求的 500 万门槛
    },
    {
        "file": "业绩-某银行安防改造.docx", "category": "performance",
        "title": "某某银行分行安防系统改造项目合同",
        "lines": [
            "项目名称：某某银行分行安防系统改造项目",
            "合同编号：HT-2025-0126",
            "甲方：某某银行股份有限公司某分行",
            "乙方：某某智能科技有限公司",
            "合同金额：人民币 675 万元",
            "签订日期：2025 年 1 月 20 日",
            "验收日期：2025 年 8 月 6 日，验收结论为合格",
            "建设内容：营业网点视频监控、门禁、报警及监控中心升级。",
        ],
    },
    {
        "file": "技术方案-视频监控系统.docx", "category": "solution",
        "title": "视频监控系统技术方案（通用版）",
        "lines": [
            "一、系统架构",
            "本方案采用前端采集、传输网络、存储与管理平台三层架构。前端采用 400 万像素网络摄像机，",
            "支持 H.265 编码与智能行为分析；传输层基于园区光纤环网；平台层部署视频管理平台，",
            "支持 GB/T 28181-2022 协议接入与级联。",
            "二、存储设计",
            "存储采用集中式 IPSAN，按 90 天存储周期配置，单路码流按 4Mbps 估算，",
            "采用 RAID6 冗余保护，单盘故障不影响录像连续性。",
            "三、平台能力",
            "视频管理平台单节点最大接入 2000 路，单台网络摄像机接入路数不低于 64 路的要求可由平台侧统一调度满足。",
            "四、运维与售后",
            "提供 7×24 小时运维值守，本地化服务团队驻场，故障响应时间不超过 2 小时，",
            "重大故障 4 小时内到场处置，质保期内免费更换故障设备。",
        ],
    },
    {
        "file": "技术方案-项目实施与质量保障.docx", "category": "solution",
        "title": "项目实施与质量保障方案（通用版）",
        "lines": [
            "一、实施组织",
            "成立以项目经理为核心的专项实施小组，项目经理具备一级建造师（机电工程）执业资格，",
            "配备技术负责人、施工员、安全员、质检员各一名。",
            "二、进度计划",
            "总工期 90 日历天。第 1-10 天完成深化设计与设备订货；第 11-40 天完成管线敷设与设备安装；",
            "第 41-60 天完成系统调试与联调；第 61-75 天完成试运行；第 76-90 天完成验收与移交。",
            "三、质量保障",
            "执行三级质量检查制度，隐蔽工程须经监理验收后方可进入下道工序，",
            "所有设备进场须提供合格证与检测报告。",
            "四、安全保障",
            "施工期间实行安全技术交底制度，高空作业与带电作业须办理作业票，",
            "配备专职安全员每日巡查，杜绝违章作业。",
        ],
    },
]


def render_knowledge(out_dir: Path) -> list[dict]:
    meta = []
    for item in KNOWLEDGE:
        path = out_dir / item["file"]
        doc = Document()
        title = doc.add_paragraph()
        _set_cn_font(title.add_run(item["title"]), "黑体", 15, True)
        for line in item["lines"]:
            p = doc.add_paragraph()
            _set_cn_font(p.add_run(line))
        doc.save(str(path))
        meta.append({k: v for k, v in item.items() if k != "lines"})
    return meta


# --------------------------------------------------------------------------
# Gold Set 输出
# --------------------------------------------------------------------------
def build_gold(sample_name: str, form: str, page_of_block: dict[int, int] | None,
               blocks: list[dict]) -> dict:
    """同一份 REQUIREMENTS 生成 gold；PDF 样本回填真实页码。"""
    block_of_req: dict[str, int] = {}
    pages_of_req: dict[str, set[int]] = {}
    for idx, block in enumerate(blocks):
        rid = block.get("req")
        if rid:
            block_of_req.setdefault(rid, idx)
            if page_of_block is not None and idx in page_of_block:
                pages_of_req.setdefault(rid, set()).add(page_of_block[idx])

    def page_for(rid: str):
        if page_of_block is None:
            return None
        idx = block_of_req.get(rid)
        return page_of_block.get(idx) if idx is not None else None

    star, qual, scoring, fmt = [], [], [], []
    for req in REQUIREMENTS:
        item = {"id": req["id"], "text": req["text"], "page": page_for(req["id"])}
        span = pages_of_req.get(req["id"])
        if span and len(span) > 1:
            # 跨页要求：page 记起始页，page_span 记完整覆盖范围
            item["page"] = min(span)
            item["page_span"] = sorted(span)
        if req["kind"] == "star":
            item["trap"] = req.get("trap", "normal")
            star.append(item)
        elif req["kind"] == "qualification":
            qual.append(item)
        elif req["kind"] == "scoring":
            item["max_score"] = req["max_score"]
            scoring.append(item)
        elif req["kind"] == "format":
            fmt.append(item["text"])

    return {
        "file": sample_name,
        "form": form,
        "annotator": "generate_dataset.py（同源生成，非人工标注）",
        "annotated_at": datetime.now().strftime("%Y-%m-%d"),
        "note": "本 gold 由脚本与文档同源产出，用于演练验收流程；正式验收须由业务同事人工独立标注并复核。",
        "project": PROJECT,
        "star_requirements": star,
        "qualifications": qual,
        "scoring_items": scoring,
        "format_requirements": fmt,
        "deadline": PROJECT["deadline"],
        "bid_bond": PROJECT["bond"],
        "expected_total_score": sum(r["max_score"] for r in REQUIREMENTS if r["kind"] == "scoring"),
    }


# --------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser(description="生成验收测试模拟数据集")
    parser.add_argument("--out", default="acceptance/data", help="输出目录")
    parser.add_argument("--clean", action="store_true", help="生成前清空输出目录")
    args = parser.parse_args()

    out = Path(args.out)
    if args.clean and out.exists():
        shutil.rmtree(out)
    tender_dir = out / "tender"
    knowledge_dir = out / "knowledge"
    gold_dir = out / "gold"
    for d in (tender_dir, knowledge_dir, gold_dir):
        d.mkdir(parents=True, exist_ok=True)

    blocks = _blocks()

    # 样本01：电子版 DOCX（含两张表格，验证表格抽取）
    name01 = "样本01_电子版_含表格.docx"
    render_docx(blocks, tender_dir / name01)
    (gold_dir / "gold_样本01.json").write_text(
        json.dumps(build_gold(name01, "docx", None, blocks), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[1/3] {name01}")

    # 样本02：电子版 PDF（精确分页，含跨页星号项陷阱）
    name02 = "样本02_电子版_跨页星号项.pdf"
    page_of_block = render_pdf(blocks, tender_dir / name02)
    gold02 = build_gold(name02, "pdf", page_of_block, blocks)
    (gold_dir / "gold_样本02.json").write_text(
        json.dumps(gold02, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    cross = [s for s in gold02["star_requirements"] if s.get("trap") == "cross_page"]
    print(f"[2/3] {name02}（共 {len(page_of_block)} 个区块，跨页项页码 {[c['page'] for c in cross]}）")

    # 样本03：纯扫描件（无文本层，验证 OCR 与告警）
    name03 = "样本03_扫描件_无文本层.pdf"
    render_pdf(blocks, tender_dir / "_tmp_text.pdf")
    render_scanned_pdf(tender_dir / "_tmp_text.pdf", tender_dir / name03)
    (tender_dir / "_tmp_text.pdf").unlink()
    (gold_dir / "gold_样本03.json").write_text(
        json.dumps(build_gold(name03, "scanned_pdf", None, blocks), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[3/3] {name03}")

    # 知识库素材
    meta = render_knowledge(knowledge_dir)
    (knowledge_dir / "_manifest.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[KB ] {len(meta)} 份素材")

    print(f"\n数据集已生成：{out.resolve()}")
    print(f"  招标文件 {len(list(tender_dir.glob('*.docx'))) + len(list(tender_dir.glob('*.pdf')))} 份")
    print(f"  知识库素材 {len(meta)} 份")
    print(f"  Gold Set {len(list(gold_dir.glob('gold_*.json')))} 份")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
