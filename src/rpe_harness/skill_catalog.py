"""Bounded local skill snapshots. Search is advisory; adapters are explicitly trusted."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import unicodedata

MAX_SKILLS = 2048
MAX_FILE = 65536
QUERY_INPUT_FORMATS = ('csv', 'tsv', 'txt', 'xlsx', 'json', 'docx', 'pdf')
XLSX_SKILL_ID = 'productivity/xlsx'
XLSX_SKILL_SHA256 = 'b302d7ac997843a757ab3c11513ea012889ebdae32f842edb44faa9a4485f19b'
XLSX_SCRIPT_SHA256 = '5ab31b1b417efea11a8af7b15c6aa5f26d6d966effefaa19af604c1fa0ca0916'
_XLSX_ADAPTER_HASHES = (
    (XLSX_SKILL_SHA256, XLSX_SCRIPT_SHA256),
    # Audited installed revision adds only the exception's Ruff suppression.
    (XLSX_SKILL_SHA256, '5f8dc99437e4b65d72cac4f99ef25d383b477926d5ae31e0e8aae6fa3266d935'),
)
BINDING_FIELDS = {'snapshot_id', 'skill_id', 'skill_sha256', 'script_sha256', 'script_path'}

# The adapter has three read-only outputs. Match the requested object separately
# from the read action so a location (e.g. "in sheet Sales") is not an output.
_BOOK = re.compile(r'(?a)\b(?:excel|xlsx|workbooks?|spreadsheets?)\b|\.xlsx\b|当前页|工作簿|活页簿|工作薄|电子表格|表格|这[份个本张](?:工作簿|电子表格|表)')
_SHEET = re.compile(r'(?a)\b(?:work)?sheets?\b|\bsheet\d+\b|工作表|工作页|(?<!电)子表|分表')
_TAB = re.compile(r'(?a)\btabs?\b|这张表|当前页|页签|标签(?:页)?|表单页|表页|哪几张表|几张表|每一?张表|表名|(?:每一?|各|所有|全部)页(?!签)|页(?:的)?(?:名|标题)')
_CELL = re.compile(r'(?a)\bcells?\b|单元格|格子')
_FORMULA = re.compile(r'(?a)\b(?:formulas?|formulae|expressions?)\b|公式|计算式|算式|表达式')
_ROW = re.compile(r'(?a)\b(?:rows?|records?|entries|values?|contents?|data|grid|matrix)\b|'
                  r'行(?:列表|数组)|逐行|按行|每[一]?行|行[列]?数据|数据行|(?:所有|全部|各|每一?)(?:原始的?|现有的?|已有的?)?行|各行|一行行|记录|明细|数据|数值|内容|单元格[的里]*(?:值|文本)|二维(?:数组|列表|值)')
_COMPLETE_SHEET_READ = re.compile(r'(?:完整|全部)(?:地)?(?:抄出|读出|读取|展示|呈现)')
_READ = re.compile(r"(?a)\b(?:read|list|listing|enumerate|show|inspect|view|see|display|present|print|"
                   r"open|extract|return|give|tell|find|identify|locate|report|dump|pull|fetch|get|reveal|examine|"
                   r"retrieve|collect|copy\s+out|export|check|name|which|what|where|how\s+many|needs?|wants?|would\s+like)\b|"
                   r'(?:我|我们)(?:想要|需要|要)|抄出来?|清点|读成|读为|读(?:取|出来?|一读)?|列(?:一下|给我|成清单|为清单)|列[出举明一全]来?|注明|罗列|枚举|展示|显示|看(?:看|一下)?|查[看询查找]|找[出到]|'
                   r'呈现|打开|写出|标出|检查|提取|取出|摘[取出录]|导出|输出|返回|告诉|给我|给出|拿到|获取|打印|盘点|统计|数一下|'
                   r'(?:要|需|得)报|报[出一下]|拿到|念一下|有哪些|有哪几|哪[些几里]|多少|几张|叫什么|叫啥|想知道|'
                   r'是(?:什么|哪些)|有(?:什么|几张)|填了什么|抄给')
_INVENTORY = re.compile(r'(?a)\b(?:names?|named|called|titles?|labels?|labeled|labelled|list|inventory|directory|count|number|how\s+many)\b|'
                        r'名(?:称|字|单)?|标题|清单|列表|目录|数量|总数|多少|几[张个]|叫啥|叫什么')
_SHEET_NAMES = re.compile(r'(?a)(?:\b(?:work)?sheets?|\btabs?)[ -]+(?:names?|titles?|inventory|directory|count)\b|'
                          r'\b(?:names?|titles?|labels?|inventory|directory|count)\s+(?:of|on|from|off|for)\s+(?:\w+\s+){0,4}(?:\bworksheets?|\bsheets?|\btabs?)\b|'
                          r'(?:工作表|页签|标签|子表|分表|页)(?:的|各自的|分别的)?(?:名(?:称|字)?|标题|清单|目录|列表|数量)')
_SHEET_COLLECTION = re.compile(r'(?a)\b(?:complete|full|entire)\s+set\s+of\s+'
                               r'(?=(?:worksheets?|sheets?|tabs?)\s+(?:names?|titles?|labels?)\b)')
_NAMED_TABS = re.compile(r'(?a)\bhow\s+many\s+(?:(?:work)?sheets?|tabs?)\b|\b(?:tabs?|(?:work)?sheets?)\s+(?:(?:are|is|each|all|individually)\s+){0,3}'
                         r'(?:called|named|label[l]?ed|by\s+name)\b|'
                         r'\b(?:tabs?|(?:work)?sheets?)\s*(?:名单|名称|名字|清单|标题)|表名|(?:标签|页签|表)(?:各自|分别|的|都|是){0,4}(?:叫|名)|(?:多少|几张|几个)[^，,。?？]{0,8}(?:表|页签)')
_ROW_OUTPUT = re.compile(r'(?a)\b(?:rows?|records?|row\s+data)\s+(?:and|as\s+well\s+as)\s+(?:the\s+)?formulas?\b|'
                         r'\bformulas?\s+and\s+(?:the\s+)?(?:rows?|records?)\b|'
                         r'(?:数据行|每行数据|行数据|记录)(?:和|及|以及|还有)公式|公式(?:和|及|以及)(?:数据行|行数据|记录)')
_OTHER = re.compile(r'(?a)\b(?:browsers?|chrome|firefox|safari|webpages?|sql|databases?|postgres(?:ql)?|'
                    r'sqlite|parquet|avro|feather|arrow|orc|hdf5|jsonl|ndjson|pdf|docx?|word|pptx?|powerpoint|slides?|screenshots?|photos?|photographs?|images?|scans?|handwritten|csv|tsv|txt|ods|xlsm|xls|html|markdown)\b|'
                    r'\bgoogle\s+sheets?\b|截图|截屏|照片|纸质|手写|浏览器|网页|数据库|幻灯片|演示文稿|飞书|在线文档|'
                    r'工作表保护密码|[.](?:csv|tsv|pdf|docx?|pptx?|xlsm|xls|ods)(?![a-z])')
_SCREENSHOT_SOURCE = re.compile(r'(?a)\bscreenshots?\b|截图|截屏')
_CHANGE = re.compile(r'(?a)\b(?:creat(?:e|ing)|add|insert|append|renam\w*|delet\w*|remov\w*|'
                     r'ascending|descending|alphabetical(?:ly)?|freeze|sort\w*|reorder\w*|rearrang\w*|revers\w*|move|swap|merg\w*|deduplicat\w*|'
                     r'filter\w*|prefix|suffix|prepend|hid(?:e|ing)|unhide|replac\w*|rewrit\w*|overwrit\w*|writ(?:e|ing)|'
                     r'edit\w*|modif\w*|chang\w*|updat\w*|correct\w*|fix|repair|'
                     r'recomput\w*|recalculat\w*|calculat(?:e|es|ing|ion)|evaluat\w*|refresh\w*|'
                     r'translat\w*|explain|summari[sz]\w*|sum|average|chart|plot|'
                     r'email|send|upload|publish|formatting|style|pivot|debug|diagnose|validate|test|compare|predict|group|rank|render|convert|save)\b|'
                     r'冻结|解冻|新增|新建|插入|追加|去重|去掉|移除|删除|删掉|合并|移动|调换|重排|排序|倒序|'
                     r'(?:从|由)(?:低到高|高到低|小到大|大到小)|按字母排列|改变|转换|from\s+right\s+to\s+left|从右到左|升序|降序|筛选|过滤|覆盖|改写|改成|加上|添加|加前缀|加后缀|改名|重命名|更名|修改|改动|替换|更新|修[复正]|'
                     r'填写|写入原|写回|批量写|重算|重新计算|求和|平均|汇总|绘图|透视|高亮|隐藏|另存|保存为|转换为|比较|对比|核算|算出|执行公式|刷新|渲染|分组|排名|计算所有|'
                     r'发送|上传|发给|邮件|解释公式|翻译|生成公式|分析原因|公式(?:正确性|.{0,24}错在哪)|排查|查错')
# These syntactic restrictions affirm read-only intent. Strip only the negated
# action, not an entire clause which might contain a separate positive command.
_READ_ONLY = re.compile(r"(?a)\b(?:without|do\s+not|don't|don’t|no|never)\s+"
                        r"(?:editing|changing|modifying|writing|saving|recalculating|recomputing|"
                        r"edit|change|modify|write|save|recalculate|recompute)\b|"
                        r'(?:不需要|不要|无需|不用|请勿|勿|不必|不)(?:再|重新)?(?:修改|改动|更改|改写|写回|重算|计算|保存)(?:原件|源文件|原文件)?')
_OMIT_DATA = re.compile(r"(?a)\b(?:without|do\s+not|don't|don’t|no\s+need\s+to)\s+(?:reading|read|listing|list)\s+"
                        r"(?:the\s+)?(?:cell\s+values|data\s+rows|rows|formulas)\b|"
                        r'(?:不需要|不要|无需|不用|不必|不)(?:再)?(?:读取|读|列出|看)(?:单元格的值|单元格值|公式|行数据|数值|数据|明细)|'
                        r"\b(?:do\s+not|don't|don’t)\s+(?:want|need)\s+(?:the\s+)?(?:data|rows|formulas|sheet\s+names)\b(?:\s+yet)?|"
                        r'(?:单元格的值|单元格值|行数据|数值|数据)(?:先)?(?:不需要|不用|不必)(?:读|看)|'
                        r'(?:不读|不看)(?:各|每张)(?:工作表|表)(?:的)?内容')
_COLUMN_PROJECTION = re.compile(
    r'(?a)\b(?:formulas?|expressions?|rows?|records?|cells?|values?)\s+'
    r'(?:in|from|within|of)\s+(?:the\s+)?columns?\s+(?:[a-z]{1,3}|[0-9]+)\b|'
    r'\b(?:only|just)\s+(?:the\s+)?columns?\s+(?:[a-z]{1,3}|[0-9]+)\b|'
    r'\b[a-z]{1,3}:[a-z]{1,3}\b|(?:[a-z]{1,3}|第?[一二三四五六七八九十0-9]+)列'
    r'(?:中|里|内)?的?(?:所有|全部)?(?:公式|表达式|记录|数据行|单元格)')
_UNSUPPORTED_DETAIL = re.compile(r'(?a)\b(?:top|first|last|bottom)\s+\d+\s+(?:rows?|records?)\b|'
                                 r'\b(?:count|number|average|sum)\s+(?:of\s+)?(?:the\s+)?rows?\b|'
                                 r'\b(?:macros?|comments?|charts?|errors?|accuracy|averages?|totals?|statistics|duplicates?|polic(?:y|ies)|rendered|formatted)\b|'
                                 r'\b(?:cross[- ]sheet\s+(?:references?|dependencies)|dependency\s+(?:graph|tree))\b|'
                                 r'\b(?:rows?\s+(?:where|whose|matching)|greater\s+than|less\s+than)\b|'
                                 r'前\s*[零一二三四五六七八九十0-9]+\s*行|行数(?!据)|多少行|多少条|列数|'
                                 r'批注|宏代码|跨表引用|跨表依赖|引用关系|引用链|依赖图|截[图屏]|图表|绘制|按显示格式|保留样式|生成(?:图|报表)|错误|有误|是否正确|异常值|不符合|大于|小于|百分比|平均值|[a-z]{1,3}[0-9]+:[a-z]{1,3}[0-9]+')


_INVALID_WORKBOOK_SUFFIX = re.compile(r'(?a)[.]xlsx(?:[a-z0-9_-]+|[.][a-z0-9]+)\b')
_WORKBOOK_FILE = re.compile(r'(?a)(?:["“《「][^"“”《》「」\n/\\]{1,128}\.xlsx["”》」]|'
                            r'[a-z0-9_.-]+\.xlsx(?![a-z0-9_-]|\.[a-z0-9]))')
# Resolve stated availability before treating file types as request keywords.
# Only an explicit affirmative workbook input can retire a missing text export.
_BOOK_SOURCE = r'(?:excel(?:\s+(?:workbook|file))?|xlsx(?:\s+file)?|workbook|spreadsheet)'
_DELIMITED_TEXT = r'(?:(?:tab|comma|delimiter)[ -](?:separated|delimited)(?:\s+(?:text|data|file))?|plain\s+text|tsv|csv)'
_ZH_BOOK_SOURCE = r'(?:excel(?:\s*工作簿)?|xlsx|工作簿|电子表格)(?:\s*(?:文件|原件))?'
_MISSING_BOOK_REFERENCE = rf'(?:(?:attached|provided|supplied|uploaded|accompanying)\s+)*{_BOOK_SOURCE}'
_MISSING_ZH_BOOK_REFERENCE = rf'(?:(?:随附|所附|已附|附上|已提供|已上传)(?:的)?\s*)*{_ZH_BOOK_SOURCE}'
_ZH_TEXT_SOURCE = r'(?:(?:制表符|逗号|分隔符)(?:分隔|隔开|分开)?(?:的)?(?:文本|文字|数据|文件)|分隔文本|纯文本|\b(?:tsv|csv)\b)'


def _missing_source(english, chinese):
    # Match a typed object's availability assertion, never an entire sentence.
    en_object = rf'(?:(?:my|our|the|a|an|original|source|old|previous|actual|current|new|real)\s+)*{english}(?:\s+(?:copy|export|file))?'
    zh_object = rf'(?:原始的?|原来(?:的)?|原版的?|原先的?|原|之前的?|旧的?)?\s*{chinese}\s*(?:导出(?:文件|件)?|副本)?'
    return re.compile(
        rf"(?a)\b(?:(?:cannot|can['’]t|could\s+not)\s+(?:find|access|locate)|no\s+longer\s+have|"
        rf"(?:do\s+not|don['’]t)\s+have(?:\s+access\s+to)?|lost)\s+{en_object}\b|"
        rf"\b(?:have|has)(?:\s+not|n['’]t)\s+(?:yet\s+)?(?:attached|provided|uploaded|supplied|received)\s+{en_object}\b|"
        rf"\b{en_object}\s+(?:(?:is|was|went|remains)\s+(?:now\s+)?(?:missing|unavailable|lost|inaccessible|gone)|"
        rf"(?:is|was)\s+no\s+longer\s+available|(?:is|was)(?:\s+not|n['’]t)\s+available)\b|"
        rf'(?:找不到|拿不到|无法(?:找到|访问|取得)|没有(?:拿到|提供|上传|附上)?|(?:尚未|还没|未)(?:提供|上传|附上)|丢失了?)\s*(?:可用的?)?{zh_object}|'
        rf'{zh_object}\s*(?:已经|已|现在)?(?:找不到了?|没(?:有)?拿到|拿不到|不可用|无法访问|丢失了?|不见了|遗失了?|不在手边|没有了)')


_MISSING_WORKBOOK = re.compile(
    _missing_source(_MISSING_BOOK_REFERENCE, _MISSING_ZH_BOOK_REFERENCE).pattern +
    rf"|\b{_BOOK_SOURCE}\s+(?:has|have)\s+(?:not(?:\s+yet)?|never)\s+been\s+(?:attached|provided|uploaded|supplied|received)\b"
    rf"|\b(?:no|neither)\s+(?:(?:original|source|actual|excel)\s+)*{_BOOK_SOURCE}\b"
    rf"|\b{_BOOK_SOURCE}\s+(?:is|was|has\s+been)(?:\s+not|n['’]t)\s+(?:yet\s+)?(?:attached|provided|uploaded|supplied|received)\b"
    rf"|\b(?:will|plan\s+to|intend\s+to)\s+(?:attach|provide|upload|supply)\s+(?:the\s+|an?\s+)?{_BOOK_SOURCE}\b"
    rf'|{_ZH_BOOK_SOURCE}\s*(?:没(?:有)?|尚未|还没)(?:传过来|收到|提供|上传|附上)|'
    rf'(?:打算|准备|将会|稍后)(?:上传|提供|附上)\s*{_ZH_BOOK_SOURCE}')
_MISSING_TEXT = _missing_source(_DELIMITED_TEXT, _ZH_TEXT_SOURCE)
_CURRENT_WORKBOOK = re.compile(
    rf'(?a)\b(?:attached|provided|uploaded|current|this|here\s+is|(?:i|we)\s+have(?:\s+attached)?)\s+'
    rf'(?:(?:the|a|an|current|actual|original|new|real)\s+)*{_BOOK_SOURCE}\b|'
    rf'\b{_BOOK_SOURCE}\s+(?:is\s+)?(?:attached|provided|uploaded|available)\b|'
    rf'(?:现有|现在有|手里有|已附上|附上|已上传|提供的|附件(?:是|中的)?|这份)\s*(?:原始的?|实际的?|新的?)?\s*{_ZH_BOOK_SOURCE}|'
    rf'{_ZH_BOOK_SOURCE}\s*(?:已附上|已上传|在附件中|可用)|'
    rf'(?:上传给你的是|补传了?|换成了?|附上了?)\s*[^，。；;]{{0,32}}{_ZH_BOOK_SOURCE}')
_AVAILABLE_WORKBOOK = re.compile(
    rf"(?a)\b(?:attached|provided|uploaded|supplied|accompanying|here\s+is|(?:i|we)\s+have(?:\s+now)?(?:\s+attached)?)\s+"
    rf'(?:(?:the|a|an|current|actual|original|new|real)\s+)*{_BOOK_SOURCE}\b|'
    rf'\b{_BOOK_SOURCE}\s+(?:is\s+)?(?:now\s+)?(?:attached|provided|uploaded|available)\b|'
    rf'(?:已附上|附上|已上传|上传给你的是|补传了?|换成了?|附件是|另附的|数据在)'
    rf'[^，。；;]{{0,24}}(?:{_ZH_BOOK_SOURCE}|{_BOOK_SOURCE})|'
    rf'{_ZH_BOOK_SOURCE}\s*(?:附在这里|已经传上来了|已传上来)')
_SUPPORTING_SOURCE = re.compile(
    r'(?a)\b(?:is|are)\s+(?:only|just)\s+(?:(?:the|a)\s+)?(?:instructions?|notes?|references?|supporting\s+material|cover\s+(?:notes?|letters?))\b|'
    r'(?:只是|仅为|仅是)[^，。；;]{0,12}(?:说明|备注|介绍|参考|辅助材料)')
_PERSONAL_CONTEXT = re.compile(
    r'(?a)^(?:我(?:们)?(?:得|要自己|会自己|自行)|(?:i|we)\s+(?:will|shall)\s+[^,;]{0,40}(?:myself|ourselves))')
_EXCLUDED_SOURCE = re.compile(
    r"(?a)^(?:ignore\b|skip\b|do\s+not\s+use\b|don't\s+use\b|不用看|不要看|忽略)[^，。；;]*$")
_NEGATED_ACTION = re.compile(
    r'(?a)\bno\s+(?:recalculation|recomputation|editing|changes?)\s+(?:is|are)\s+(?:needed|required)\b|'
    r"\b(?:do\s+not|don't|don’t|never|without)\s+"
    r"(?:sort(?:ing)?|filter(?:ing)?|rearrang(?:e|ing)|remove|removing|edit(?:ing)?|chang(?:e|ing)|modif(?:y|ying)|sav(?:e|ing)|"
    r"recalculat(?:e|ing)|recomput(?:e|ing)|refresh(?:ing)?)"
    r"(?:\s+or\s+(?:sort|filter|rearrange|remove|edit|change|modify|save|recalculate|recompute))*"
    r"(?:\s+(?:calculations?|anything|it|them|any\s+(?:records?|rows?|cells?)))?\b|"
    r'(?:别|不用|不需要|不要|不必|无需|勿|不)(?:再|重新)?(?:按字母)?'
    r'(?:重算|调整|修(?:改|复|正)?|改(?:变|动|写)?|转换|排序|排列|筛选|过滤|统计|保存)'
    r'(?:或(?:统计|排序|排列|筛选|过滤|转换|保存))*'
    r'(?:\s*(?:excel|xlsx|公式|文件|工作簿|原件|任何设置|任何单元格值|任何值))?')
_CURRENT_TEXT = re.compile(
    rf'(?a)\b(?:have|provided|attached|uploaded|pasted?|given|input\s+is|'
    rf'all\s+(?:i|we)\s+have(?:\s+left)?\s+is|'
    rf'(?:read|from|in)\s+(?:this|the|my))\s+'
    rf'(?:(?:only|just|a|an|some|the|my|a\s+copy\s+of|pasted)\s+)*{_DELIMITED_TEXT}\b|'
    rf'\b{_DELIMITED_TEXT}(?:\s+(?:copy|export|file))?\s+is\s+(?:all\s+(?:i|we)\s+have|the\s+only\s+input)\b|'
    rf'(?:只剩|仅剩|只有|手头有|提供的?是|贴出的是|输入是|从|读取)\s*'
    rf'(?:下列|下面|这[份段个]|一[段份个]|一份以|用|以|按|的|另存的|导出的)*\s*{_ZH_TEXT_SOURCE}')
_DELIMITED_FILE = re.compile(r'(?a)(?:["“《「][^"“”《》「」\n/\\]{1,128}\.(csv|tsv)["”》」]|'
                             r'[a-z0-9_.-]+\.(csv|tsv)(?![a-z0-9_-]|\.[a-z0-9]))')
_FILE_SUFFIX = re.compile(r'(?a)\.([a-z][a-z0-9]{0,7})(?![a-z0-9_])')
# A name or a string literal can mention Excel without making the containing
# list, website or schema a workbook. Detect the outer object independently.
_QUOTED_LABEL = re.compile(r"""(?a)["“《「‘`][^"“”《》「」‘’`\n]{1,128}["”》」’`]|(?<!\w)'[^'\n]{1,128}'(?!\w)""")
_EXTERNAL_OBJECT = re.compile(
    r'(?a)\b(?:attachments?|inputs?|sources?|files?)\s+(?:is|are)\s+(?:(?:only|a|an|the)\s+)*(?:json|yaml|xml)\b|'
    r'(?:附件|输入|来源|文件)(?:是|为)\s*(?:json|yaml|xml)\b|'
    r'\b(?:json|yaml|xml)\s+(?:schema|objects?|arrays?|keys?|fields?|properties|documents?|files?)\b|'
    r'\b(?:keys?|fields?|properties|elements?|strings?)\s+(?:in|from|of)\s+(?:\w+\s+){0,4}(?:json|yaml|xml)\b|'
    r'(?:json|yaml|xml)\s*(?:中|里|的|文件|文档|数组|对象|结构|键)|(?:数组|对象)(?:中|里|的)(?:所有)?(?:字符串|键|字段)|'
    r'\b(?:sharepoint|notion|confluence|website|web\s+site|web\s+page|portal|training\s+site)\b'
    r'.{0,64}\b(?:lists?|pages?|navigation|menus?|sections?|libraries|library|tabs?)\b|'
    r'\b(?:lists?|pages?|sections?|navigation|menus?|libraries|library)\b.{0,64}'
    r'\b(?:sharepoint|notion|confluence|website|portal)\b|网站|页面(?:导航|栏目|标签)|培训系统|课程栏目')
_CALCULATED_RESULT = re.compile(r'(?a)\b(?:calculated|evaluated|computed)\s+(?:values?|results?)\b|'
                                r'\bformulas?\s+(?:results?|outputs?)\b|\bresults?\s+(?:of|for)\b|'
                                r'计算(?:结果|值)|求值(?:结果)?|算出来的值')
_CACHED_RESULT = re.compile(r'(?a)\b(?:cached|last[- ]saved)\b|缓存|上次保存的(?:计算)?(?:值|结果)')
_OMIT_SHEET_NAMES = re.compile(r"(?a)\b(?:do\s+not\s+(?:want|need)|don't\s+(?:want|need)|skip)\s+"
                               r"(?:the\s+)?(?:worksheet|sheet|tab)\s+names?\b|"
                               r'(?:不需要|不要|不用|别给我)(?:列出|显示|看)?(?:工作表|页签|标签)(?:的)?名(?:称|字)?|'
                               r'(?:不要|不用|不需要)(?:工作表|表格)(?:的)?内容|\bnot\s+(?:the\s+)?(?:worksheet|sheet|tab)\s+titles?\b')
_ENUMERATE_SHEETS = re.compile(r'(?a)\b(?:which|what|list|enumerate|show|display|inventory|identify|name)\s+'
                                r'(?:(?:me|are|all|every|each|the|of|existing|available|these|its)\s+){0,5}'
                                r'(?:worksheets?|sheets?|tabs?)\b|(?:哪[些几]|所有|全部|各个|各张|每一张)'
                                r'(?:的)?(?:工作表|工作页|分表|子表|页签|标签|表)|(?:工作表|页签|标签).{0,12}(?:哪[些几]|叫什么|叫啥)')
_NEGATED_READ = re.compile(r"(?a)\b(?:do\s+not|don't|don’t|never)\s+(?:read|list|show|extract)\b|"
                           r'(?:不用|不必|不需(?:要)?|不要|勿)(?:读取|列出|查看|显示|提取)')
_MULTISHEET = re.compile(r'(?a)\b(?:all|every|each|multiple)\s+(?:(?:the|of\s+the)\s+)?(?:work)?sheets?\b|'
                         r'(?:所有|全部|每一?|各个|各张|每张|多张)(?:的)?(?:工作表|子表|页签)')
_SECOND_ACTION = re.compile(r'(?a)\b(?:then|after\s+that|also\s+please)\b|(?:然后|顺便|接着|另外再)|[，,;；]\s*再(?=\S)')
_REQUEST_START = re.compile(
    r"(?a)^(?:(?:先|再|首先|随后|接着|然后|这一步|只)\s*)*(?:(?:please|can\s+you|could\s+you|would\s+you|i\s+need|we\s+need|i\s+want|we\s+want)\b|"
    r"(?:read|list|show|display|extract|return|give|tell|find|inspect|print|identify|enumerate|name|which|what|how)\b|"
    r'(?:请|麻烦|帮我|能否|能把|要查看|只读|直接|把|给我|我想|我需要|读取|读出|列出|展示|显示|查看|哪些|多少))')
_NOMINAL_OUTPUT = re.compile(r'(?a)\b(?:raw\s+rows?|cell\s+values?|row\s+data|formula\s+(?:text|locations?))\b|'
                             r'逐行数据|行数据|单元格值|公式(?:原文|文本|位置|清单)')
_SHEET_CONTENT = re.compile(r"(?a)\b(?:what(?:'s|’s|\s+is)\s+in|everything\s+(?:in|on)|as\s+rows)\b|"
                            r'填了什么|写了什么|逐格|一格一格|存了什么')


# Rows include their header, but the adapter cannot project only the header,
# select cells, filter the sheet inventory or resolve inter-sheet dependencies.
_HEADER = re.compile(r'(?a)\b(?:headings?|headers?|column\s+names?)\b|表头|列名|字段名')
_INCLUDED_HEADER = re.compile(
    r'(?a)\b(?:including|include|with|retain|retaining|preserve|preserving|keeping|keep|starting\s+(?:with|at|from)|and|along\s+with)\s+'
    r'(?:(?:its|their|the|source|original|existing|first|column|row|all)\s+){0,4}(?:headings?|headers?|column\s+names?)\b|'
    r'\b(?:headings?|headers?)\s+and\s+(?:(?:all|the|data)\s+){0,3}rows?\b|'
    r'(?:包含|包括|含|连同|连|和|及|带上?|保留|从)(?:原(?:有|始)?的?|第?一行的?|最上面的?)?(?:表头|列名)|'
    r'(?:表头|列名)(?:在内|和|及|与)(?:各行|每行|所有行|全部行|数据|记录)?|'
    r'\b(?:headers?|headings?)\s+included\b|(?:表头|列名)(?:也)?(?:带上|保留|包括)')
_CELL_ADDRESS = r'\$?[a-z]{1,3}\$?[1-9][0-9]{0,6}'
_NAMED_SHEET_ADDRESS = re.compile(r'(?a)\b(?:(?:work)?sheet|tab)\s+' + _CELL_ADDRESS + r'\b|\b'
                                  + _CELL_ADDRESS + r'\s+(?:(?:work)?sheet|tab)\b')
_SPECIFIC_CELL = re.compile(r'(?a)(?<![a-z0-9_.])' + _CELL_ADDRESS + r'(?![a-z0-9_.])')
_SHEET_CONDITION = re.compile(
    r'(?a)\b(?:tabs?|(?:work)?sheets?)\s+(?:whose|where|matching|starting|ending|marked|colou?red|'
    r'(?:that|which)\s+(?:are|have|match|contain|start|end)|with\s+(?:a\s+|the\s+)?(?:colou?r|red|blue|green))\b|'
    r'\b(?:red|blue|green|yellow|orange|hidden|visible|protected|colou?r[- ]coded)\s+'
    r'(?:(?:colou?red|workbook)\s+)?(?:tabs?|(?:work)?sheets?)\b|'
    r'\b(?:tabs?|sheets?)\s+are\s+(?:red|blue|green|yellow|hidden|visible|protected)\b|'
    r'\b(?:tab|sheet)\s+colou?rs?\b|(?:红|蓝|绿|黄|橙|紫|白|黑)色|颜色|底色|标色|可见的|受保护的|'
    r'以.{1,20}(?:开头|结尾)|名称(?:包含|含有|满足|匹配)')
_SHEET_RELATION = re.compile(r'(?a)\b(?:references?|depends?|links?)\s+(?:on\s+|to\s+)?'
                             r'(?:each\s+other|one\s+another|other\s+(?:work)?sheets?)\b|'
                             r'(?:互相|相互|彼此|之间)(?:的)?(?:引用|依赖|关联|链接)|'
                             r'(?:引用|依赖)(?:了)?(?:其他|其它|别的)(?:工作表|表|页签)')


# The three contracts return complete native collections. Text after a requested
# collection can identify its source, or describe its fields/presentation. An
# extra predicate, comparison or independent task changes the contract.
_SUBSET = re.compile(
    r'(?a)\b(?:except(?:ing)?|exclud(?:e|es|ing)|omit(?:ting)?|skip(?:ping)?|discard(?:ing)?|'
    r'restrict(?:ed)?\s+to|other\s+than|limited\s+to|at\s+least|at\s+most)\b|'
    r'\bretain(?:ing)?\s+(?:(?:only|just)\s+)?(?:the\s+)?(?:first|last)(?:\s+[0-9]+)?\s+(?:rows?|cells?|records?)\b|'
    r'\b(?:sheets?|tabs?|rows?|records?|formulas?)\s+(?:marked|having|meeting|matching|whose|where|'
    r'(?:that|which)\s+(?:have|lack|match|contain|start|end|meet|use|depend|include))\b|'
    r'排除|剔除|扣除|跳过|忽略(?:那些|其中|所有)|除去|以外的|其(?:他|余)(?:的)?(?:行|表|记录).{0,5}(?:别|勿|不要)|'
    r'(?:只|仅)(?:给我|返回|展示|显示|保留|列出?|看|要|读)?[^，。；;]{0,36}(?:符合|满足|设[了置]|标[为记]|大于|小于|不含|含有|出现过)')
_DIAGNOSTIC = re.compile(
    r'(?a)\b(?:whether|why|diagnos\w*|verify|validate|investigate|interpret|infer|detect|'
    r'decide|determine|flag|explain|reason\s+for|meaning\s+of|double[- ]count\w*)\b|'
    r'判断|判定|推断|诊断|分析|排查|说明.{0,12}(?:含义|原因)|是否|有没有.{0,15}(?:错|重复|遗漏|多算|少算)')
_MULTI_SOURCE = re.compile(
    r'(?a)\b(?:since|versus|vs|compared\s+to|relative\s+to|differences?)\b|'
    r'\b(?:between|across)\s+(?:the\s+)?(?:two|both|different|versions?|revisions?)\b|'
    r'\b(?:older|newer|previous|earlier|prior|other|second)\s+(?:version|revision|copy|workbook|file)\b|'
    r'\b(?:both|two|different)\s+(?:workbooks?|spreadsheets?|files?|revisions?|versions?|copies)\b|'
    r'(?:两|多|不同)(?:份|个|本|版|种版本)(?:[^，。；]{0,12})(?:工作簿|文件|表格|版本)|'
    r'(?:旧版|新版|前一版|上一版|两版|新旧版|不同版本|版本间|版本之间)')
_CLAUSE_BREAK = re.compile(
    r'(?a)[,，;；。.!?！？]+|\b(?:and|as\s+well\s+as|along\s+with|together\s+with|in\s+addition\s+to|plus|while)\b|'
    r'并且|而且|以及|还有|另附|附带|同时|(?<![合一])并(?!非)|还(?:要|需|得)|另外|'
    + _SECOND_ACTION.pattern.removeprefix('(?a)'))
# Chinese field coordination must be checked just like English "and". Keep
# it separate from metadata-role parsing, where a saved/read modifier can govern
# a whole coordinated noun group ("原存的合并区域和冻结窗格").
_FIELD_CLAUSE_BREAK = re.compile(_CLAUSE_BREAK.pattern + r'|和|及|与|、')
_SHEET_METADATA_NOUN = re.compile(
    r'(?a)\b(?:used[ -](?:cell[ -])?(?:ranges?|area(?:[ -]address)?)|dimensions?|max_row|max_col|'
    r'merged(?:[ -]cell)?[ -](?:ranges?|regions?)(?:\s+(?:addresses?|coordinates?))?|charts?\s+counts?|number\s+of\s+charts|'
    r'freeze_panes|autofilter(?:\s+(?:ranges?|references?))?|named[- ]table\s+ranges?|'
    r'protection\s+(?:states?|flags?)|(?:saved|stored|existing)\s+protection(?:\s+(?:states?|flags?))?|merged[ -]cell\s+metadata|defined_names|defined\s+names)\b|'
    r'使用区域|已用区域|单元格范围|行列数|图表数量|图表个数|自动筛选区域|自动筛选范围|'
    r'命名表区域|命名表范围|保护(?:状态|标记)|定义(?:的)?名称|已定义名称|命名区域|已保存的合并坐标|冻结点|'
    r'\bcell\s+range\s+(?:it|each\s+worksheet)\s+occupies\b')
_SHEET_METADATA_AMBIGUOUS = re.compile(
    r'(?a)\bfreeze[ -]panes?(?:\s+location)?\b|合并(?:单元格)?(?:区域|范围)(?:(?:的)?(?:地址|坐标))?|冻结窗格')
_STORED_STATE_ZH = r'(?:(?:原来|原先|原有|现有|已有|当前)(?:的)?(?:(?:保存|存储)(?:过)?的?)?|(?:原存|已保存|已存储)(?:过)?的?)'
_METADATA_STATE = re.compile(
    r'(?a)(?:existing|stored|saved|current|their|its|each|corresponding)\s*$|'
    + _STORED_STATE_ZH + r'$|(?:各自|每张表)(?:的)?$')
_POSTFIX_FIELD_READ = re.compile(r'^(?:也|都)?(?:一起|一并)?(?:显示|列出|给出|展示)(?:出来)?\s*$')
_TABLE_METADATA_GROUP = re.compile(
    r'(?:命名)?表格(?:的)?(?:名称|名字|名)(?:和|及|、)(?:对应的?)?(?:区域|范围)(?:地址)?|'
    r'(?:命名)?表格定义')
_SHEET_METADATA_TOKEN = 'native_sheet_metadata'


def _sheet_metadata_roles(text):
    """Keep stored field nouns distinct from actions such as merging cells."""
    def metadata(match):
        preceding = _CLAUSE_BREAK.split(text[:match.start()])[-1]
        following = _CLAUSE_BREAK.split(text[match.end():])[0]
        if (_READ.search(preceding) or _METADATA_STATE.search(preceding)
                or _POSTFIX_FIELD_READ.fullmatch(following)):
            return ' ' + _SHEET_METADATA_TOKEN + ' '
        return match.group()

    # Defined names carry their stored reference text in this same inventory.
    text = re.sub(r'(?:定义(?:的)?名称|已定义名称)\s*(?:和|及|以及)(?:各自|对应)?的?引用内容',
                  ' ' + _SHEET_METADATA_TOKEN + ' ', text)
    text = _TABLE_METADATA_GROUP.sub(' ' + _SHEET_METADATA_TOKEN + ' ', text)
    text = _SHEET_METADATA_AMBIGUOUS.sub(metadata, text)
    return _SHEET_METADATA_NOUN.sub(' ' + _SHEET_METADATA_TOKEN + ' ', text)


_FIELD_TERMS = {
    'sheets': ('sheet sheets worksheet worksheets tab tabs name names title titles label labels labeled labelled '
               'called order spelling inventory list directory each individual left right leftmost following native_sheet_metadata',
               '页签 标签 标签页 工作表 工作页 表名 叫 什么 名 名称 名字 标题 目录 清单 拼写 顺序 顺序名称 念 报 抄给'),
    'rows': ('row rows grid record records entries data array arrays cells cell values value contents '
             'column columns header headers heading headings blank blanks empty position positions places matrix',
             '行 逐行 按行 各行 记录 数据 值 数值 内容 二维 数组 列 表头 标题 第一行 单元格 字段名 空值 空白 原表头 位置'),
    'formulas': ('formulas formula formulae expressions expression strings string text cells cell '
                 'address addresses reference references location locations position positions coordinates belongs belong '
                 'stored cached cache caches value values result results blank empty null containing',
                 '公式 原公式 算式 表达式 原文 文本 标出 旧 单元格 格子 页名 地址 坐标 位置 对应 保存 已存 缓存 值 数值 结果 空值 空白'),
}
_FIELD_FILLER = (
    'a an the i me my we our to for with their its it them they those of from in on by as at per or all '
    'only just every each any first one existing original present current unchanged raw exactly keeping keep everything active back this these across '
    'preserve preserving retain retaining include includes including included intact order ordered sequence appearance file workbook table '
    'sheet worksheet tab spreadsheet source attached same given recorded written shown displayed are is be '
    'that which whatever contain contains when was were last saved left even if may where there themselves '
    'give show list tell return read print please can could need out as starting time alongside together '
    'already entire whole complete full original spelling without loss accompanying'.split())
_FIELD_FILLER_ZH = (
    '其 从 把 将 给 我 要 请 能 能把 吗 只需 只要 只 就 也 都 并 一并 及 以及 和 与 它们 它 这些 其中 每个 各自 分别 相应 对应 '
    '有 的 是 在 所在 所 里 里面 中 上 表 原表 格 本 工作簿 文件 这个 这份 附件 所附 附上的 这张 当前 给我 就好 就行 即可 一起 连同 连 包括 包含 保留 保持 照录 照着 照 按 原样 '
    '原来 原来的 原始 原 有 文件 出现 次序 顺序 依次 先后 逐个 全部 所有 完整 现有 已有 已保存的 同时 第一 '
    '直接 读出 读出来 读取 输出 列出 列一下 给我 显示 展示 告诉 给出 报一下 报出 不变 也要 一行一行 一行一行地 每一 起来 再 原样 第一行 首行 计算缓存 写 写的 是什么 什么 抄录 逐一 出来 现存 过 这一步 原值 所含 全').split()


def _field_vocabulary(mode):
    english, chinese = _FIELD_TERMS[mode]
    words = sorted(set(_FIELD_FILLER).union(english.split()))
    phrases = sorted(set(_FIELD_FILLER_ZH).union(chinese.split()), key=lambda phrase: (-len(phrase), phrase))
    return re.compile(r"(?a)\b(?:" + '|'.join(words) + r")\b|"
                      + '|'.join(phrases) + r"|[\s'’():：、/—-]+")


_FIELD_LANGUAGE = {mode: _field_vocabulary(mode) for mode in _FIELD_TERMS}
_OUTPUT_OBJECT = {'sheets': re.compile(_SHEET.pattern + '|' + _TAB.pattern.replace('(?a)', '') + '|' + _SHEET_METADATA_TOKEN),
                  'rows': re.compile(_ROW.pattern + '|' + _COMPLETE_SHEET_READ.pattern), 'formulas': _FORMULA}
_READ_ARGUMENT = re.compile(r'(?a)\b(?:list|show|display|read|extract|return|identify|enumerate|give|print|find|inspect|needs?|wants?)\s+'
                            r'(?:me\s+)?(.{1,100}?)(?:\s+(?:of|from|in|on|off|with|at|where|whose|for|into|as)\b|$)')
_SHEET_AS_SOURCE = re.compile(r'(?a)(?:the\s+|this\s+|our\s+)?(?:[a-z0-9]+\s+){0,3}(?:sheet|worksheet|tab|workbook)')
_FORMULA_CELLS = re.compile(r'(?a)(?:if|when)\s+(?:a|any|the)\s+cell(?:\s+(?:in|on)\s+'
                            + _SHEET_AS_SOURCE.pattern.removeprefix('(?a)')
                            + r')?\s+(?:contains|holds|has)\s+a\s+formula')
_SELECTOR_ZH = re.compile(r'(?:只|仅)(?:给我|列出?|显示|返回|保留|读(?:取)?|要|看)([^，。；;]{1,40}?)的'
                          r'(?:那些|这些)?(?:工作表|页签|标签|记录|[数据]*行|公式)')
_ATTRIBUTIVE_ZH = re.compile(r'(?:工作簿|表格|文件|附件|当前页)(?:中|里(?:面)?)([^，。；;]{1,36}?)的'
                             r'(?:那些|所有|全部)?(?:工作表|页签|记录|数据行|公式)')
_PREDICATE_ZH = re.compile(r'(?:设置|配置|匹配|符合|满足|包含|含有|标为|被标|启用|尚未|处于|缺少|'
                           r'等于|属于|拥有|省略)[^，。；;]{0,26}的(?:那些|这些)?(?:工作表|页签|记录|数据行|行)')
_SCOPE_INTRO = re.compile(r'(?a)\b(?:with|whose|where|provided\s+that|limited\s+to)\s+')
_KEEP_BLANKS = re.compile(r"(?a)\b(?:without|do\s+not|don't|don’t|never)\s+"
                          r"(?:skip(?:ping)?|omit(?:ting)?|exclud(?:e|ing)|dropp?ing)\s+(?:any\s+)?"
                          r"(?:blank|empty)\s+(?:rows?|cells?|values?|entries)\b|"
                          r'(?:不要|不用|不能|不)(?:跳过|省略|剔除)(?:原有的?)?(?:空白|空)(?:行|格|值|单元格)')
_PURPOSE = re.compile(r'(?a)(?:\b(?:so\s+(?:that\s+)?(?:i|we)\s+can|for\s+(?:my|our)\s+)'
                      r'(?:\s*(?:own|later))?\s*(?:review(?:\s+notes)?|reference|notes|checklist)'
                      r'(?:\s+(?:them|it))?(?:\s+(?:myself|ourselves|later))?|'
                      r'\bfor\s+(?:the|our|my)\s+(?:(?:weekly|monthly|quarterly|annual|team)\s+){0,2}'
                      r'(?:review|meeting|checklist|briefing)|'
                      r'供(?:本周|本月|本季度|月底|下周|团队|内部){0,2}(?:复核|审阅|会议|例会)(?:使用|参考|用)?|'
                      r'(?:我|我们)(?:要|会|拿去|用来|用于)?(?:自己|人工|自行)(?:核对|核算|复核|检查|审阅|审)|'
                      r'\bto\s+put\s+in\s+my\s+notes|'
                      r'方便(?:我|我们)(?:了解|查看)(?:文件|工作簿)(?:结构|概况)|'
                      r'(?:我|我们)(?:要|需)(?:填|填写)(?:交接单|登记表)|'
                      r'\b(?:i|we)\s+need\s+an?\s+overview\s+of\s+the\s+attached\s+file)\s*$')


_FIELD_PRESENTATION = re.compile(
    r'(?a)\bleft\s+in\s+place\b|\b(?:that|which)\s+(?:hold|contain|store)\s+(?:them|these)\b|'
    r'\b(?:actual|stored|provided|uploaded|supplied|retaining|preserving|beside|currently\s+present)\b|'
    r'\buse\s+(?=(?:stored|cached)\b)|'
    r'(?:列|整理)(?:成|为)(?:清单|列表)|'
    r'附上\s*(?=(?:all\b|各|每一?|所有|全部|其|对应|工作表|单元格|公式|(?:原有|现有|已有)的?\s*native_sheet_metadata))|逐条|每条|带上|带着|实际存在的?|从左到右|原样')
_PRESERVED_ORDER = re.compile(
    r'(?a)\b(?:in\s+)?(?:the|their|its)\s+order\s+'
    r'(?:in\s+which\s+)?(?:they|these|the\s+(?:sheets|tabs|rows))\s+(?:appear|occur|are\s+stored)\b|'
    r'(?:按|照|遵循|保持)?(?:文件|工作簿|原件)?(?:中|里)?(?:原有|原先|原来|既有|已有)(?:的)?(?:排列|顺序|次序)')
_NATIVE_QUANTIFIER = re.compile(
    r'(?:(?:每一?|各)(?:张|个|条)?|整(?:份|本|张|个))(?=(?:工作表|页签|标签|公式|记录|数据行|行数据))')
_FORMULA_CONTENT = re.compile(r'(?:公式|表达式|算式)(?:的)?内容')
_STORED_FORMULA_VALUE = re.compile(
    r'(?:(?:上次|原来|原先|原有|已有)(?:的)?)?(?:保存|存储)(?:过)?的(?:计算)?(?:值|结果)')
_FORMULA_CACHE_VALUE = re.compile(r'(?a)\b(?:cached|stored|saved)\s+(?:values?|results?)\b')
_EMPTY_FORMULA_CACHE = re.compile(
    r'(?:没有|没|未(?:保存|存储|存)?)(?:计算)?缓存(?:值|结果)?(?:时|的(?:地方|公式))?'
    r'(?:就)?(?:把)?(?:缓存)?(?:留空|用空值表示)(?:即可)?')
_FORMULA_CELL_FIELD = re.compile(
    r'(?a)\bcell\s+(?:addresses?|references?|locations?|positions?)\b|单元格(?:地址|坐标|位置)|格子(?:地址|位置|坐标)')
_ROW_REPRESENTATION_FIELD_ZH = (
    r'(?:(?:原本|原有|中间)(?:的)?)?(?:空(?:白)?(?:单元格|格子|格|位)(?:的)?(?:位置)?|'
    r'单元格(?:原值|值)|(?:文本|字符串)?(?:编号|编码)|表头)')
_ROW_PRESERVATION_ZH = re.compile(
    _ROW_REPRESENTATION_FIELD_ZH + r'(?:(?:和|及|与|、)' + _ROW_REPRESENTATION_FIELD_ZH + r')*'
    r'(?:均|都|也)?(?:按|照)?原(?:样|值|位置)(?:保留|返回|保持)')
_IDENTIFIER_TEXT_PRESERVATION = re.compile(
    r'(?:编号|编码)(?:原本|原来|本来)是(?:文本|字符串)(?:就)?(?:保持|保留)(?:为)?(?:文本|字符串)')
_FORMULA_LOCATION_GROUP = re.compile(
    r'(?:工作表|页签|页)(?:的)?名(?:称|字)?(?:和|及|与|、)(?:单元格|格子)(?:地址|位置|坐标)')
_GENERAL_INSPECTION = re.compile(
    rf"(?a)^(?:i|we)\s+(?:want|need|would\s+like)\s+to\s+(?:know|see)\s+"
    rf"what(?:\s+is|['’]s)\s+(?:in|inside)\s+(?:(?:this|the|my|our)\s+)?{_BOOK_SOURCE}"
    r'(?:\s+before\s+opening\s+(?:a|the|any)\s+(?:sheet|worksheet|tab))?$|'
    rf'^(?:i|we)\s+(?:need|want|would\s+like)\s+(?:a|an)\s+(?:direct\s+)?(?:view|overview)\s+of\s+'
    rf'(?:(?:the|this|my|our|attached|uploaded|supplied)\s+)*{_BOOK_SOURCE}$')


def _native_field_groups(text, mode):
    """Resolve a shared modifier before splitting coordinated native fields."""
    if mode == 'rows':
        text = _ROW_PRESERVATION_ZH.sub(' values unchanged ', text)
        return _IDENTIFIER_TEXT_PRESERVATION.sub(' values unchanged ', text)
    if mode == 'formulas':
        def location(match):
            # An explicitly complete sheet-name inventory is another output,
            # whereas a formula's adjacent sheet/cell fields share one record.
            if re.search(r'(?:所有|全部|每张|各张)(?:的)?$', text[:match.start()]):
                return match.group()
            return ' worksheet cell address '
        return _FORMULA_LOCATION_GROUP.sub(location, text)
    return text


def _native_field_roles(text, mode):
    """Normalize native collections and fields without erasing business qualifiers."""
    text = _native_field_groups(text, mode)
    text = re.sub(r'(?:各|每一?)(?:个|张)?(?:工作表|页签|表)(?:中|里)?', ' worksheet ', text)
    if mode == 'sheets':
        text = re.sub(r'逐页|每页', ' worksheet ', text)
        text = re.sub(r'原名', ' name ', text)
    text = _NATIVE_QUANTIFIER.sub(' all ', text)
    if mode == 'rows':
        # Blank slots and string identifiers describe the representation of
        # the same raw values, rather than an additional business field.
        text = re.sub(r'(?:原本的?|原有的?|中间的?)?(?:空白|空)(?:单元格|格子)', ' blank cells ', text)
        text = re.sub(r'(?:单元格|格子)(?:中|里)?(?:存的|保存的)', ' cell ', text)
        text = re.sub(r'(?:文本|字符串)(?:编号|编码)', ' values ', text)
        text = re.sub(r'空(?:白)?(?:单元格|格子|格)', ' blank cells ', text)
        text = re.sub(r'(?:按|照)(?:原值|原样)', ' unchanged ', text)
        text = re.sub(r'(?a)\b(?:leave|leaving)\b', ' keep ', text)
        text = re.sub(r'(?:像|例如)\s*values\s+(?:[0-9]+|["“][^"”]+["”])\s*这样的(?:值|内容)',
                      ' values ', text)
        text = re.sub(r'(?:原本|原有)(?:存的|保存的)(?:值|内容)', ' values ', text)
        text = re.sub(r'(?:也)?(?:留在|保留在|保持在)(?:相应|对应|原有|原来)?位置', ' positions ', text)
        text = re.sub(r'(?:空位|空格|空白单元格)(?:留空|保持空白)|(?:原本|原有)空格', ' blank cells ', text)
        text = re.sub(r'单元格原值|(?:完整)?二维值', ' cell values ', text)
        text = re.sub(r'只读(?:一[次遍])?', ' ', text)
        text = re.sub(r'顺序(?:保持|照|按)(?:原)?文件(?:里|中)(?:的)?(?:样子|顺序|次序)', ' order ', text)
    text = _PRESERVED_ORDER.sub(' order ', text)
    if mode == 'formulas':
        text = _STORED_FORMULA_VALUE.sub(' cached results ', text)
        text = _EMPTY_FORMULA_CACHE.sub(' cached blank results ', text)
        text = re.sub(r'(?:文件)?(?:没(?:有)?|未)(?:保存|存)(?:过)?(?:计算)?结果的(?:地方|公式)'
                      r'(?:就)?(?:把)?(?:缓存)?留空(?:即可)?|'
                      r'没有缓存的结果(?:就)?用空值表示', ' cached blank values ', text)
        text = re.sub(r'单元格编号', ' cell address ', text)
        text = re.sub(r'(?:所在|所属)表名', ' worksheet ', text)
        text = re.sub(r'写法', ' formula text ', text)
        text = re.sub(r'(?a)\bwhere\s+(?:it|each\s+formula)\s+is\s+located\b', ' location ', text)
        text = re.sub(r'缓存(?:值|结果)?(?:如果|若)?(?:有|存在|可用)(?:时|就)?(?:也|一起|一并)?(?:列出|显示|给出|保留)',
                      ' cached values ', text)
        text = re.sub(r'对(?:附件|所附)?\s*(?:excel|xlsx|工作簿)\s*(?:做|进行)(?:只读)?检查', ' workbook ', text)
        text = re.sub(r'(?:所在|所属)(?:的)?(?:工作表|页签|表|页)(?:名(?:称|字)?)?', ' worksheet ', text)
        text = _FORMULA_CONTENT.sub(' formula text ', text)
        text = re.sub(r'公式(?:记录|清单)', ' formulas ', text)
        if _FORMULA_CELL_FIELD.search(text) and _FORMULA.search(text):
            text = _SHEET_NAMES.sub(' worksheet ', text)
    return text


_FORMULA_SHEET_FIELD = re.compile(
    r'(?a)(?:each|their|its|corresponding|belongs?\s+to)|每条|各自|所在|所属|对应')


_CONTEXT_CLAUSE = re.compile(
    r"(?a)^(?:for|before|during|in\s+order\s+to|so\s+that)\b|"
    r"^(?:i|we|my|our|the|this|that|a|an|it|its)\b.{0,120}\b(?:am|is|are|was|were|has|have|says|said)\b|"
    r'^(?:我(?:们)?(?:在|正|得|要自己|会自己)|[^，。]{1,12}说)|'
    r'(?:要用|使用|参考|用途|背景)(?:就好|即可)?$|^(?:为了|供).{1,60}$')


_SOURCE_CONTEXT = re.compile(
    r'(?a)^(?:这[本份张个][^，。;]{0,16})?(?:excel|xlsx|工作簿|当前页|活页簿|电子表格)'
    r'(?:文件)?[^，。;]{0,24}(?:是|有|已经|当前|打开后|要移交|交给)|'
    r'^[^，。;]{1,24}(?:用的|收的)[^，。;]{0,16}(?:工作簿|excel|xlsx)|'
    r'^要登记[^，。;]{1,24}交来的\s*(?:工作簿|excel|xlsx)$')


def _requested_text(text):
    """Separate initial context from the command and its field continuations.

    Explicit transformations remain part of the task. Unrecognized imperative
    prefixes are retained as an unsupported request instead of silently dropped.
    Source compatibility is checked independently by the caller.
    """
    clauses = _SOURCE_CLAUSE.split(text)
    if any(_REQUEST_START.search(clause.strip()) and any(
            pattern.search(clause) for pattern in (_SHEET_NAMES, _ROW, _FORMULA))
            for clause in clauses[1:]):
        clauses = [' workbook ' if _GENERAL_INSPECTION.fullmatch(clause.strip()) else clause
                   for clause in clauses]
    start = next((index for index, clause in enumerate(clauses)
                  if _REQUEST_START.search(clause.strip())
                  and (not re.match(r'^我(?:们)?想了解', clause.strip())
                       or _CLAUSE_BREAK.search(clause) or re.search(r'总结|解释', clause)
                       or any(pattern.search(clause) for pattern in (_SHEET, _TAB, _ROW, _FORMULA)))), None)
    if start is None:
        return text, False
    preceding, unknown_action = [], False
    for clause in clauses[:start]:
        clause = clause.strip()
        if not clause:
            continue
        if _PERSONAL_CONTEXT.search(clause) and _PURPOSE.fullmatch(clause):
            continue
        if (_FORMULA_CELLS.fullmatch(clause)
                or any(pattern.search(clause) for pattern in (_CHANGE, _DIAGNOSTIC, _SUBSET))):
            preceding.append(clause)
            continue
        if re.search(r'(?a)\b(?:needs?|wants?)\b', clause):
            preceding.append(clause)
            if not any(pattern.search(clause) for pattern in (_SHEET, _TAB, _ROW, _FORMULA)):
                unknown_action = True
            continue
        if (_CONTEXT_CLAUSE.search(clause) or _PERSONAL_CONTEXT.search(clause)
                or _SOURCE_CONTEXT.search(clause) or any(_field_clause(clause, mode) for mode in _FIELD_TERMS)):
            continue
        # English subjects and prepositional context are distinguishable from
        # a bare verb command such as "Resize the photograph". Chinese direct
        # request markers are handled by _REQUEST_START.
        if re.match(r"(?a)^(?:i|we|i['’]m|i['’]ve|in|on|at|from|if|when|our|my|the|a|an|this|that|it)\b", clause):
            continue
        if re.search(r'(?a)\b(?:sent|received|supplied|attached|said)\b', clause):
            continue
        if _READ.search(clause) and any(pattern.search(clause) for pattern in (_SHEET, _TAB, _ROW, _FORMULA)):
            preceding.append(clause)
            continue
        if re.match(r'^(?:不用|不必|不要|无需|别|勿|我|为|做|要做|想)|^.{1,24}前(?:我|我们)', clause):
            continue
        unknown_action = True
    requested = ', '.join(preceding + clauses[start:])
    if not any(pattern.search(requested) for pattern in (_SHEET, _TAB, _ROW, _FORMULA)):
        # "The worksheet names are needed for my notes. Please list them."
        return text, unknown_action
    return requested, unknown_action


def _field_clause(text, mode):
    # Recognized read verbs, source references and collection names have the same
    # meaning in a field modifier as in the main request. Normalize them before
    # checking the remaining native fields, while leaving unknown business
    # nouns and restrictions visible to the closed field grammar.
    formula_location = mode == 'formulas' and (
        _FORMULA_SHEET_FIELD.search(text) or re.match(r'(?a)^\s*(?:include|including)\b', text))
    text = _native_field_roles(text, mode)
    text = _FIELD_PRESENTATION.sub(' ', text)
    if formula_location:
        text = _SHEET_NAMES.sub(' worksheet ', text)
    # Selecting the active worksheet identifies a source, rather than a row
    # predicate or a request to filter the workbook's sheet inventory.
    text = re.sub(r'(?a)(?:这[本份张个]\s*)?(?:excel|xlsx|工作簿)\s*'
                  r'(?:当前|目前)选中的工作表', ' workbook worksheet ', text)
    text = re.sub(r'(?:当前|目前)活动表', ' worksheet ', text)
    text = _BOOK.sub(' workbook ', text)
    text = _OUTPUT_OBJECT[mode].sub(' ' + mode + ' ', text)
    text = re.sub(r'(?a)\b' + mode + r'\s+(?:inventory|list|collection)\b', mode, text)
    text = re.sub(r'名为\s*(?=worksheet|工作表|页签|的工作表)', ' ', text)
    text = _SHEET.sub(' worksheet ', _TAB.sub(' worksheet ', text))
    text = _READ.sub(' ', text)
    if mode == 'rows':
        text = _INCLUDED_HEADER.sub(' ', text)
    # Resolve source locators and compound field nouns before their state
    # adjectives, so "current active sheet" keeps its source role.
    text = re.sub(_STORED_STATE_ZH, ' original ', text)
    if not text.strip():
        return True
    position = 0
    while position < len(text):
        token = _FIELD_LANGUAGE[mode].match(text, position)
        if token is None:
            return False
        position = token.end()
    return bool(position)


def _source_read_argument(text):
    # Modal/infinitive read verbs do not change a named worksheet's source role.
    text = _READ.sub(' ', text).strip()
    text = re.sub(r'(?a)^(?:to\s+)+', '', text)
    return bool(_SHEET_AS_SOURCE.fullmatch(text))


def _supported_scope(text, mode):
    """After the requested collection, accept only modifiers that describe that same native output."""
    if _SUBSET.search(text) or _DIAGNOSTIC.search(text) or _MULTI_SOURCE.search(text) or _PREDICATE_ZH.search(text):
        return False
    text = _native_field_groups(text, mode)
    for marker in (_SELECTOR_ZH, _ATTRIBUTIVE_ZH):
        for restriction in marker.finditer(text):
            if (_SHEET_METADATA_TOKEN in restriction[1]
                    and re.match(r'(?:带有|有|没有|无)', restriction[1])):
                return False
            if not _field_clause(restriction[1], mode):
                return False
    output = _OUTPUT_OBJECT[mode]
    seen_request = False
    seen_source_prelude = False
    # A postfix read verb can govern several Chinese fields in the same
    # sentence. Share that action across their noun groups, while still
    # validating every continuation against the selected native schema.
    read_groups = {part.strip() for group in _SOURCE_CLAUSE.split(text)
                   if _READ.search(group) or _INVENTORY.search(group)
                   for part in _FIELD_CLAUSE_BREAK.split(group)}
    field_groups = {part.strip() for group in _SOURCE_CLAUSE.split(text)
                    if output.search(group) and _FIELD_CLAUSE_BREAK.search(group)
                    for part in _FIELD_CLAUSE_BREAK.split(group)}
    for clause in _FIELD_CLAUSE_BREAK.split(text):
        # An explicit purpose ending in a known review/meeting noun adds no task.
        clause = _PURPOSE.sub('', clause).strip()
        if not seen_request and _PERSONAL_CONTEXT.search(clause) and not _REQUEST_VERB.search(clause):
            continue
        if not clause:
            continue
        if seen_request:
            if _field_clause(clause, mode):
                continue
            return False
        if mode == 'formulas' and _FORMULA_CELLS.fullmatch(clause):
            # The adapter's native collection is exactly the cells containing formulas.
            seen_request = True
            continue
        native_inventory = mode == 'sheets' and _INVENTORY.search(clause) and _field_clause(clause, mode)
        has_output = output.search(clause) or native_inventory
        if _REQUEST_START.search(clause) and not has_output:
            head = _READ_ARGUMENT.search(clause)
            if _field_clause(clause, mode) or head and _source_read_argument(head[1]):
                seen_source_prelude = True
                continue
            return False
        if not has_output and clause in field_groups and not _field_clause(clause, mode):
            # A source prelude ends at its workbook/worksheet reference, with
            # only native modifiers after it. Unknown possessive fields cannot
            # disappear merely because the known field follows a conjunction.
            sources = [match for pattern in (_BOOK, _SHEET, _TAB)
                       for match in pattern.finditer(clause)]
            source_tail = clause[max(match.end() for match in sources):] if sources else None
            if (not (source_tail is not None and _field_clause(source_tail, mode))
                    and not _CONTEXT_CLAUSE.search(clause) and not _PERSONAL_CONTEXT.search(clause)):
                return False
        if (seen_source_prelude and not has_output and not _field_clause(clause, mode)
                and not _CONTEXT_CLAUSE.search(clause) and not _PERSONAL_CONTEXT.search(clause)):
            # Once a source-reading request has started, a new unknown command
            # cannot disappear merely because the native collection is later.
            return False
        if (output.search(clause) or native_inventory) and (_READ.search(clause) or _INVENTORY.search(clause)
                                      or _REQUEST_START.search(clause) and _READ.search(text)
                                      or clause in read_groups
                                      or _NOMINAL_OUTPUT.search(clause)):
            seen_request = True
            if mode == 'sheets' and _SHEET_METADATA_TOKEN in clause and not _field_clause(clause, mode):
                return False
            # A field introduction may enumerate the native fields (e.g. formula
            # addresses and cached values). It cannot request an unrelated field.
            head = _READ_ARGUMENT.search(clause)
            if head and not _field_clause(head[1], mode):
                if mode == 'sheets' or not _source_read_argument(head[1]):
                    return False
            for scope in _SCOPE_INTRO.finditer(clause):
                suffix = clause[scope.end():]
                if (mode == 'sheets' and scope.group().strip() == 'with'
                        and _SHEET_METADATA_TOKEN in suffix
                        and not re.match(r'(?a)(?:their|its|each|corresponding)\b', suffix)):
                    return False
                if not _field_clause(suffix, mode):
                    return False
    return seen_request


# Availability statements describe the input, while request clauses describe the
# deliverable. Keep the latter intact so unsupported second actions still reject.
_SOURCE_STATEMENT = re.compile(
    r"(?a)\b(?:have|received|attached|provided|uploaded|missing|unavailable|lost|stale|obsolete|older|previous)\b|"
    r'原件|附件|上传|补传|换成|昨天|之前|打包|导出件|只剩|仅剩|只有|没拿到')
_REQUEST_VERB = re.compile(
    r"(?a)\b(?:read|list|show|display|extract|return|give|tell|find|inspect|print|identify|enumerate|"
    r"reconstruct|mark|sort|filter|compare|recalculate|rename|delete|write|save|need|needs|want|wants|"
    r"which|what|how)\b|"
    r'请|给我|我要|读取|读出|列出|展示|显示|返回|提取|抄给|告诉|能把|有哪些|有哪几|判断|排序|筛选')
_SOURCE_CLAUSE = re.compile(r'[，,。!?！？;；]+|[.](?![a-z0-9])')
_BACKGROUND_SOURCE = re.compile(
    r'(?a)\b(?:old|older|previous|stale|obsolete|missing|unavailable|lost|yesterday)\b|昨天|之前|原先|旧|过期|找不到|拿不到')


def _inspection_source(text):
    """Resolve explicitly available source types before ordinary topic matching."""
    text = unicodedata.normalize('NFKC', text)
    # Relative/past upload qualifiers describe an already provided source.
    # An imperative '上传' remains a separate action.
    text = re.sub(r'(?:(?:我(?:们)?)(?:已经|已)?|已经|已)?(?:新|刚)?上传的', ' provided ', text)
    text = re.sub(r'已(?:经)?上传(?=\s*(?:excel|xlsx|工作簿))', ' provided ', text)
    if _INVALID_WORKBOOK_SUFFIX.search(text):
        return None
    text = _WORKBOOK_FILE.sub(' workbook ', text)
    text = re.sub(r'(?a)(?<![a-z0-9_.-])[.]xlsx\b', ' workbook ', text)
    text = _DELIMITED_FILE.sub(lambda match: ' ' + (match[1] or match[2]) + ' ', text)
    # Quoted sheet titles can themselves sound like statements about a file.
    context = _QUOTED_LABEL.sub(' ', text)
    missing = list(_MISSING_WORKBOOK.finditer(context))
    available = list(_AVAILABLE_WORKBOOK.finditer(context))
    if missing:
        if not available or available[-1].start() < missing[-1].end():
            return None
        text = _MISSING_WORKBOOK.sub(' ', text)
        context = _QUOTED_LABEL.sub(' ', text)
    current = bool(available or _CURRENT_WORKBOOK.search(context))
    if current:
        text = _MISSING_TEXT.sub(' ', text)
        context = _QUOTED_LABEL.sub(' ', text)
    elif _CURRENT_TEXT.search(context):
        return None
    clauses = []
    for clause in _SOURCE_CLAUSE.split(text):
        context = _QUOTED_LABEL.sub(' ', clause)
        if (current and _SUPPORTING_SOURCE.search(context) and _OTHER.search(context)
                and not _REQUEST_VERB.search(context)
                and (not _SCREENSHOT_SOURCE.search(context) or bool(available))):
            continue
        if (current and _OTHER.search(context) and _EXCLUDED_SOURCE.fullmatch(context.strip())
                and not _CLAUSE_BREAK.search(context)):
            continue
        # Remove only the source-presentation verb. Adjectival instructions
        # such as '需要删除空行的工作簿' must retain their requested action.
        declaration = re.sub(r'已上传|上传给你的是', ' ', context)
        if ((_SOURCE_STATEMENT.search(context) or _BACKGROUND_SOURCE.search(context)
                or _AVAILABLE_WORKBOOK.search(context))
                and not _SHEET_NAMES.search(context)
                and (not _SCREENSHOT_SOURCE.search(context) or bool(available))
                and not any(match.group() not in {'export', '导出'}
                            and not re.search(r'不用|不要|无需|不必', declaration[max(0, match.start() - 2):match.start()])
                            for match in _READ.finditer(declaration))
                and not any(pattern.search(declaration) for pattern in (
                    _REQUEST_VERB, _CHANGE, _DIAGNOSTIC, _UNSUPPORTED_DETAIL, _SUBSET))
                and (not _EXTERNAL_OBJECT.search(context)
                     or current and _BACKGROUND_SOURCE.search(context))
                and (not _OTHER.search(context) or current and _BACKGROUND_SOURCE.search(context))):
            # A selected workbook makes statements about yesterday's PDF or a
            # stale export irrelevant to what is read now. Preserve native object
            # evidence for pronouns such as "its rows" in the following request.
            if _BOOK.search(context) or _SHEET.search(context):
                clauses.append('workbook')
            continue
        clauses.append(clause)
    return ', '.join(clauses)


def _inspection_intent(text, input_format):
    """Return an inferred output, literal evidence, and whether metadata fallback is inappropriate."""
    text = _inspection_source(text)
    if text is None:
        return None, [], True
    # A supplied-source adjective is part of the workbook reference. Normalize
    # it after availability checks so it cannot invent a missing input.
    text = re.sub(r'(?:随附|已附)(?:的)?(?=\s*(?:excel|xlsx|工作簿|电子表格))',
                  ' attached ', text)
    foreign_file = any(_OTHER.fullmatch(suffix) for suffix in _FILE_SUFFIX.findall(text))
    text = _sheet_metadata_roles(text)
    # A set of native names denotes a collection; a standalone "set" is an action.
    text = _SHEET_COLLECTION.sub(' all ', text)
    # Covering both states preserves the complete inventory; a state predicate
    # or a request to report visibility still remains unsupported.
    text = re.sub(r'可见和隐藏的(?:工作表|页签|表)(?:都算|都包括|都要)', ' all worksheets ', text)
    text = re.sub(r'(?a)\bboth\s+visible\s+and\s+hidden\s+(?:worksheets?|sheets?|tabs?)\b',
                  ' all worksheets ', text)
    # A quoted worksheet title is a source locator, independent of its label.
    text = re.sub(r'(?a)(?:' + _QUOTED_LABEL.pattern.removeprefix('(?a)')
                  + r')(?:工作表|页签|页|表)', ' worksheet ', text)
    text = _QUOTED_LABEL.sub(' ', text).replace('.xlsx', ' workbook ')
    text = re.sub(r"(?a)\b(workbook|spreadsheet|worksheet|sheet|tab|xlsx|excel)['’]s\b", r'\1', text)
    if _FORMULA.search(text):
        # Saved results are the formula cache, including an absent cache. Keep
        # positive calculation/write actions outside these complete field units.
        text = _STORED_FORMULA_VALUE.sub(' cached results ', text)
        text = _EMPTY_FORMULA_CACHE.sub(' cached blank results ', text)
        text = _FORMULA_CACHE_VALUE.sub(' cached results ', text)
    simplified = _OMIT_SHEET_NAMES.sub(' ', _OMIT_DATA.sub(
        ' ', _READ_ONLY.sub(' ', _NEGATED_ACTION.sub(' ', text))))
    simplified = _KEEP_BLANKS.sub(' ', simplified)
    restricted = simplified != text
    text = simplified
    source_book = _BOOK.search(text) or _SHEET.search(text)
    explicit_book = input_format == 'xlsx' or re.search(_BOOK_SOURCE + '|' + _ZH_BOOK_SOURCE, text)
    incompatible_source = _OTHER.search(text) or _EXTERNAL_OBJECT.search(text)
    text, unknown_action = _requested_text(text)
    if _FORMULA.search(text):
        text = _FORMULA_CONTENT.sub(' formula text ', text)
        text = re.sub(r'公式(?:记录|清单)', ' formulas ', text)
    sheet, tab = _SHEET.search(text), _TAB.search(text)
    sheet_metadata = _SHEET_METADATA_TOKEN in text
    formula = _FORMULA.search(text)
    row = _ROW.search(text) or _SHEET_CONTENT.search(text)
    if not row and (sheet or tab) and not _SHEET_NAMES.search(text):
        row = _COMPLETE_SHEET_READ.search(text)
    book, read, inventory = _BOOK.search(text), _READ.search(text), _INVENTORY.search(text)
    mutation = _CHANGE.search(text)
    unsupported = any(pattern.search(text) for pattern in (
        _OTHER, _EXTERNAL_OBJECT, _UNSUPPORTED_DETAIL, _COLUMN_PROJECTION, _NEGATED_READ))
    if mutation or unsupported or foreign_file or incompatible_source or unknown_action:
        # Preserve bare format topics for ordinary skill discovery.
        return None, [], bool(read or sheet or tab or formula or row or mutation)
    scoped = source_book or book or sheet or input_format == 'xlsx' or (formula and _CELL.search(text))
    if input_format not in (None, 'xlsx') or not scoped:
        return None, [], bool(read and (sheet or tab or formula or row))
    mixed_outputs = ((row or formula) and sheet_metadata
                     or row and _SHEET_NAMES.search(text) or formula and _ROW_OUTPUT.search(text))
    if mixed_outputs or (restricted and not read) or (row and not formula and _MULTISHEET.search(text)):
        return None, [], True
    if _SPECIFIC_CELL.search(_NAMED_SHEET_ADDRESS.sub(' sheet ', text)) or _SHEET_RELATION.search(text):
        return None, [], True
    if _HEADER.search(text) and (not row or formula or not _INCLUDED_HEADER.search(text)):
        return None, [], True
    if (sheet or tab) and _SHEET_CONDITION.search(text):
        return None, [], True
    if formula and _CALCULATED_RESULT.search(text) and not _CACHED_RESULT.search(text):
        return None, [], True
    if formula:
        mode, target = 'formulas', formula
    elif row:
        mode, target = 'rows', row
    elif sheet_metadata or (sheet or tab) and (_SHEET_NAMES.search(text) or _ENUMERATE_SHEETS.search(text)
            or _NAMED_TABS.search(text) or read and inventory and explicit_book):
        mode, target = 'sheets', sheet or tab or re.search(_SHEET_METADATA_TOKEN, text)
    else:
        return None, [], bool(read and (book or sheet or tab))
    action = read or inventory or _NOMINAL_OUTPUT.search(text)
    if not action:
        return None, [], False
    if not _supported_scope(text, mode):
        return None, [], True
    return mode, [action.group(), target.group()], True


def _registered_xlsx_bytes(skill_sha256, script_sha256):
    return (skill_sha256, script_sha256) in _XLSX_ADAPTER_HASHES


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':')).encode('utf-8')


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _absolute(value):
    path = Path(os.path.abspath(Path(value).expanduser()))
    if '..' in Path(value).parts:
        raise ValueError('paths cannot contain traversal')
    cursor = Path(path.anchor)
    for part in path.parts[1:]:
        cursor /= part
        if cursor.is_symlink():
            raise ValueError('paths cannot contain symlinks')
    return path


def _read(path, limit=MAX_FILE):
    path = _absolute(path)
    if os.name == 'nt':
        from .path_binding import read_regular_file
        return read_regular_file(path, max_bytes=limit)
    from .path_binding import _directory, _read_descriptor
    parent = _directory(path.parent)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('source must be a regular file')
        return _read_descriptor(fd, limit)
    finally:
        os.close(fd)


def _scalar(text):
    text = text.strip()
    if text.startswith('"'):
        try:
            return json.loads(text)
        except ValueError:
            # YAML quoted strings can contain escapes outside JSON's subset.
            return text[1:-1] if text.endswith('"') else text
    if text.startswith("'") and text.endswith("'"):
        return text[1:-1].replace("''", "'")
    return text


def _metadata(raw, fallback):
    """Read a conservative metadata subset, never interpret YAML tags or skill templates."""
    text = raw.decode('utf-8', errors='strict')
    if not text.startswith('---\n') or '\n---' not in text[4:]:
        raise ValueError('skill requires delimited frontmatter')
    header = text[4:].split('\n---', 1)[0]
    result = {'name': fallback, 'description': '', 'tags': []}
    lines = header.splitlines()
    for index, line in enumerate(lines):
        found = re.fullmatch(r'(name|description):\s*(.*)', line)
        if found:
            key, value = found.groups()
            if value in {'>', '|', '>-', '|-'}:
                following = []
                for following_line in lines[index + 1:]:
                    if following_line and not following_line.startswith((' ', '\t')):
                        break
                    following.append(following_line.strip())
                value = ' '.join(following)
            result[key] = _scalar(value)
        tag = re.fullmatch(r'\s+tags:\s*\[(.*)\]\s*', line)
        if tag:
            result['tags'] = [_scalar(value) for value in tag[1].split(',') if value.strip()]
    if (not isinstance(result['name'], str) or not re.fullmatch(r'[\w.-]{1,160}', result['name'])
            or not isinstance(result['description'], str)):
        raise ValueError('skill name or description is invalid')
    result['dynamic'] = bool(re.search(r'^deps:|!`|\$\{|\{\{', text, re.M))
    return result


def validate_skill_binding(binding):
    """Exact pinned implementation and immutable snapshot seal, independent of descriptions."""
    if type(binding) is not dict or set(binding) != BINDING_FIELDS:
        raise ValueError('skill binding fields are invalid')
    if (binding['skill_id'] != XLSX_SKILL_ID
            or not _registered_xlsx_bytes(binding['skill_sha256'], binding['script_sha256'])
            or not isinstance(binding['snapshot_id'], str)
            or not re.fullmatch('[a-f0-9]{64}', binding['snapshot_id'])):
        raise ValueError('skill adapter is not explicitly registered')
    if (not isinstance(binding['script_path'], str) or not Path(binding['script_path']).is_absolute()
            or '..' in Path(binding['script_path']).parts or '\x00' in binding['script_path']):
        raise ValueError('snapshot script path must be absolute without traversal')
    path = _absolute(binding['script_path'])
    suffix = Path('skills/productivity/xlsx/scripts/xlsx_read.py')
    if len(path.parts) < 6 or Path(*path.parts[-5:]) != suffix:
        raise ValueError('script is not in a registered snapshot path')
    snapshot = path.parents[4]
    manifest = _read(snapshot / 'snapshot.json', 8 * 1024 * 1024)
    if snapshot.name != binding['snapshot_id'] or _sha(manifest) != binding['snapshot_id']:
        raise ValueError('snapshot seal differs from binding')
    document = json.loads(manifest)
    rows = [row for row in document['entries'] if row['skill_id'] == XLSX_SKILL_ID]
    if (len(rows) != 1 or rows[0]['skill_sha256'] != binding['skill_sha256']
            or rows[0].get('script_sha256') != binding['script_sha256']):
        raise ValueError('snapshot entry differs from binding')
    if (_sha(_read(path)) != binding['script_sha256']
            or _sha(_read(path.parent.parent / 'SKILL.md')) != binding['skill_sha256']):
        raise ValueError('snapshot skill or helper bytes changed')
    if (_sha(_read(rows[0]['source_path'])) != binding['skill_sha256']
            or _sha(_read(rows[0]['script_source_path'])) != binding['script_sha256']):
        raise ValueError('original skill or helper changed after synchronization')
    return binding


class SkillCatalog:
    def __init__(self, db_path, owned_root):
        from .storage import stamp_state_schema
        self.db_path = _absolute(db_path)
        self.owned_root = _absolute(owned_root)
        self.owned_root.mkdir(parents=True, exist_ok=True)
        self.snapshots = self.owned_root / 'skill-snapshots'
        self.snapshots.mkdir(exist_ok=True)
        _absolute(self.snapshots)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS rpe_skill_snapshots (
                    snapshot_id TEXT PRIMARY KEY, document BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS rpe_skill_current (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), snapshot_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS rpe_skill_temperature (
                    skill_id TEXT PRIMARY KEY, temperature TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS rpe_skill_trust (
                    snapshot_id TEXT NOT NULL, skill_id TEXT NOT NULL,
                    PRIMARY KEY(snapshot_id,skill_id));''')
            stamp_state_schema(db)

    @contextmanager
    def _connect(self):
        from .storage import _check_state_schema
        _absolute(self.db_path)
        db = sqlite3.connect(self.db_path, timeout=10)
        try:
            _check_state_schema(db)
        except BaseException:
            db.close()
            raise
        try:
            with db:
                yield db
        finally:
            db.close()

    def _document(self, snapshot_id=None):
        with self._connect() as db:
            if snapshot_id is None:
                row = db.execute('SELECT snapshot_id FROM rpe_skill_current WHERE singleton=1').fetchone()
                if row is None:
                    return None, {'entries': []}
                snapshot_id = row[0]
            if not isinstance(snapshot_id, str) or not re.fullmatch('[a-f0-9]{64}', snapshot_id):
                raise ValueError('snapshot id must be SHA256')
            row = db.execute('SELECT document FROM rpe_skill_snapshots WHERE snapshot_id=?', (snapshot_id,)).fetchone()
        if row is None:
            raise KeyError('snapshot not found')
        raw = bytes(row[0])
        if _sha(raw) != snapshot_id or _read(self.snapshots / snapshot_id / 'snapshot.json', 8 * 1024 * 1024) != raw:
            raise ValueError('snapshot integrity failed')
        return snapshot_id, json.loads(raw)

    def sync(self, skill_root):
        root = _absolute(skill_root)
        if not root.is_dir():
            raise ValueError('skill root must be an existing directory')
        old_id, old = self._document()
        entries, content = [], {}
        # Do not follow links. Retain skipped directory/file links as unavailable records.
        for directory, dirs, files in os.walk(root, followlinks=False):
            directory = Path(directory)
            for name in list(dirs):
                if (directory / name).is_symlink():
                    relative = (directory / name).relative_to(root).as_posix()
                    entries.append({'skill_id': relative, 'name': name, 'description': '', 'tags': [],
                                    'source_path': str(directory / name / 'SKILL.md'), 'status': 'symlink',
                                    'skill_sha256': None, 'load_name': None})
                    dirs.remove(name)
            if 'SKILL.md' not in files:
                continue
            path = directory / 'SKILL.md'
            relative = directory.relative_to(root).as_posix()
            if relative == '.':
                relative = directory.name
            entry = {'skill_id': relative, 'source_path': str(path), 'status': 'available',
                     'name': directory.name, 'description': '', 'tags': [], 'skill_sha256': None}
            if relative.startswith('.archive/'):
                entry['archived'] = True
            try:
                raw = _read(path)
                entry.update(_metadata(raw, directory.name), skill_sha256=_sha(raw))
                content[relative + '/SKILL.md'] = raw
                # Hermes restore_skill flattens archive paths. Recognize this
                # registered implementation by both pinned contents, never its name alone.
                if relative == XLSX_SKILL_ID or (entry['name'] == 'xlsx' and
                        (entry.get('archived') or relative == 'xlsx')):
                    helper = directory / 'scripts/xlsx_read.py'
                    try:
                        helper_raw = _read(helper)
                        entry.update(script_sha256=_sha(helper_raw), script_source_path=str(helper))
                        content[relative + '/scripts/xlsx_read.py'] = helper_raw
                    except (OSError, ValueError):
                        entry['helper_status'] = 'unavailable'
            except (OSError, ValueError, UnicodeError) as error:
                entry['status'] = 'symlink' if path.is_symlink() else 'unavailable'
                entry['issue'] = type(error).__name__
            entries.append(entry)
            # Support files cannot become extra skills or execute during discovery.
            dirs[:] = [name for name in dirs if name not in {'scripts', 'references', 'templates', 'assets', 'tests'}]
            if len(entries) > MAX_SKILLS:
                raise ValueError('skill snapshot exceeds 2048 skills')
        if len(entries) > MAX_SKILLS:
            raise ValueError('skill snapshot exceeds 2048 skills')
        relocated = [row for row in entries if row['skill_id'] != XLSX_SKILL_ID
            and row.get('status') == 'available'
            and _registered_xlsx_bytes(row.get('skill_sha256'), row.get('script_sha256'))
            and (row.get('archived') or row['skill_id'] == 'xlsx')]
        if len(relocated) == 1 and not any(row['skill_id'] == XLSX_SKILL_ID for row in entries):
            row = relocated[0]
            previous = row['skill_id']
            row['skill_id'] = XLSX_SKILL_ID
            for suffix in ('/SKILL.md', '/scripts/xlsx_read.py'):
                content[XLSX_SKILL_ID + suffix] = content.pop(previous + suffix)
        entries.sort(key=lambda row: row['skill_id'])
        names = {}
        for row in entries:
            for alias in {row['name'], Path(row['skill_id']).name, row['skill_id']}:
                names.setdefault(alias, []).append(row['skill_id'])
        for row in entries:
            row['load_name'] = (row['name'] if len(names[row['name']]) == 1 else
                                row['skill_id'] if len(names[row['skill_id']]) == 1 else None)
            row['resolution_status'] = 'unique' if len(names[row['name']]) == 1 else 'ambiguous'
            row['category'] = row['skill_id'].split('/')[0] if '/' in row['skill_id'] else None
        document = {'schema_version': 'rpe.skill-catalog/v1', 'source_root': str(root), 'entries': entries}
        raw = _canonical(document)
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError('skill metadata snapshot exceeds its byte budget')
        snapshot_id = _sha(raw)
        target = self.snapshots / snapshot_id
        if not target.exists():
            with tempfile.TemporaryDirectory(prefix='skill-sync-', dir=self.owned_root) as temporary:
                stage = Path(temporary) / snapshot_id
                stage.mkdir()
                (stage / 'snapshot.json').write_bytes(raw)
                for relative, data in content.items():
                    destination = stage / 'skills' / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(data)
                    destination.chmod(0o400)
                try:
                    os.rename(stage, target)
                except FileExistsError:
                    pass
        if _read(target / 'snapshot.json', 8 * 1024 * 1024) != raw:
            raise ValueError('snapshot collision or corruption')
        with self._connect() as db:
            db.execute('INSERT OR IGNORE INTO rpe_skill_snapshots VALUES (?,?)', (snapshot_id, raw))
            db.execute('INSERT INTO rpe_skill_current VALUES (1,?) ON CONFLICT(singleton) DO UPDATE SET snapshot_id=excluded.snapshot_id', (snapshot_id,))
        before, after = {r['skill_id']: r for r in old['entries']}, {r['skill_id']: r for r in entries}
        return {'snapshot_id': snapshot_id, 'previous_snapshot_id': old_id,
                'added': sorted(after.keys() - before.keys()), 'removed': sorted(before.keys() - after.keys()),
                'changed': sorted(k for k in before.keys() & after.keys() if before[k] != after[k]),
                'total': len(entries), 'issues': [r for r in entries if r['status'] != 'available']}

    def lookup(self, skill_id, snapshot_id=None):
        snapshot_id, document = self._document(snapshot_id)
        rows = [r for r in document['entries'] if r['skill_id'] == skill_id]
        if len(rows) != 1:
            raise KeyError('skill not found')
        row = dict(rows[0], snapshot_id=snapshot_id)
        row['skill_path'] = str(self.snapshots / snapshot_id / 'skills' / skill_id / 'SKILL.md')
        row['adapter_status'] = 'no_adapter'
        row['temperature'] = 'cold' if row.get('archived') else 'warm'
        with self._connect() as db:
            temp = db.execute('SELECT temperature FROM rpe_skill_temperature WHERE skill_id=?', (skill_id,)).fetchone()
            trusted = db.execute('SELECT 1 FROM rpe_skill_trust WHERE snapshot_id=? AND skill_id=?', (snapshot_id, skill_id)).fetchone()
        if temp and not row.get('archived'):
            row['temperature'] = temp[0]
        if row['status'] == 'available':
            try:
                if _sha(_read(row['skill_path'])) != row['skill_sha256']:
                    raise ValueError('snapshot changed')
                if row.get('script_sha256'):
                    helper = Path(row['skill_path']).parent / 'scripts/xlsx_read.py'
                    if _sha(_read(helper)) != row['script_sha256']:
                        raise ValueError('snapshot helper changed')
            except (ValueError, OSError):
                row['status'] = 'corrupt'
            if row['status'] == 'available':
                try:
                    if _sha(_read(row['source_path'])) != row['skill_sha256']:
                        row['status'] = 'stale'
                    elif row.get('script_source_path') and _sha(_read(row['script_source_path'])) != row['script_sha256']:
                        row['status'] = 'stale'
                except (OSError, ValueError):
                    row['status'] = 'stale'
        if (skill_id == XLSX_SKILL_ID and not row.get('dynamic')
                and _registered_xlsx_bytes(row['skill_sha256'], row.get('script_sha256'))):
            row['adapter_status'] = 'trusted' if trusted and row['status'] == 'available' else 'untrusted'
            row['capabilities'] = ['xlsx.inspect', 'tabular.deduplicate']
            row['input_formats'] = ['xlsx', 'csv']
            if row['adapter_status'] == 'trusted':
                row['skill_binding'] = {'snapshot_id': snapshot_id, 'skill_id': skill_id,
                    'skill_sha256': row['skill_sha256'], 'script_sha256': row['script_sha256'],
                    'script_path': str(Path(row['skill_path']).parent / 'scripts/xlsx_read.py')}
        else:
            row['capabilities'], row['input_formats'] = [], []
        row['executable'] = row['adapter_status'] == 'trusted'
        return row

    def trust_adapter(self, skill_id, snapshot_id=None):
        row = self.lookup(skill_id, snapshot_id=snapshot_id)
        if row['status'] != 'available' or row['adapter_status'] not in {'untrusted', 'trusted'}:
            raise ValueError('no registered adapter for current skill bytes')
        with self._connect() as db:
            db.execute('INSERT OR IGNORE INTO rpe_skill_trust VALUES (?,?)', (row['snapshot_id'], skill_id))
        return self.lookup(skill_id, snapshot_id=row['snapshot_id'])['skill_binding']

    def set_temperature(self, skill_id, temperature):
        self.lookup(skill_id)
        if temperature not in {'warm', 'cold'}:
            raise ValueError('temperature must be warm or cold')
        with self._connect() as db:
            db.execute('INSERT INTO rpe_skill_temperature VALUES (?,?) ON CONFLICT(skill_id) DO UPDATE SET temperature=excluded.temperature', (skill_id, temperature))
        return self.lookup(skill_id)

    def query(self, q, input_format=None, capability=None, include_cold=True, limit=5, snapshot_id=None,
              *, output_mode=None):
        """Find advisory candidates. An explicit output mode restricts results to its registered adapter."""
        if (not isinstance(q, str) or len(q.encode('utf-8')) > 4096 or type(limit) is not int
                or not 1 <= limit <= 10 or type(include_cold) is not bool
                or input_format is not None and input_format not in QUERY_INPUT_FORMATS
                or capability is not None and not isinstance(capability, str)):
            raise ValueError('invalid bounded query')
        snapshot_id, document = self._document(snapshot_id)
        query = q.casefold()
        output_address = False
        incompatible = capability == 'xlsx.inspect' and input_format not in (None, 'xlsx')
        if output_mode is not None:
            from .skill_inspection import CAPABILITY, MODES
            if not isinstance(output_mode, str) or output_mode not in MODES:
                raise ValueError('unknown xlsx.inspect output mode')
            address = query.strip()
            incompatible = (input_format not in (None, 'xlsx') or capability not in (None, CAPABILITY)
                            or address in MODES and address != output_mode)
            output_address = address in ('', CAPABILITY, output_mode)
        if incompatible:
            return {'snapshot_id': snapshot_id, 'kind': 'suggestion_only', 'candidates': [],
                    'reason': 'no_adapter'}
        tokens = set(re.findall(r'[\w.-]+', query))
        if capability is None or output_mode is not None:
            mode, alias, inspection_request = _inspection_intent(query, input_format)
        else:
            mode, alias = None, []
            inspection_request = capability == 'xlsx.inspect' and _inspection_source(query) is None
        candidates = []
        for raw in document['entries']:
            if raw['status'] != 'available' or raw['load_name'] is None:
                continue
            registered = (raw['skill_id'] == XLSX_SKILL_ID and not raw.get('dynamic')
                          and _registered_xlsx_bytes(raw['skill_sha256'], raw.get('script_sha256')))
            if output_mode is not None and (not registered or mode and output_mode != mode):
                continue
            if capability and (not registered or capability not in {'xlsx.inspect', 'tabular.deduplicate'}):
                continue
            metadata = ' '.join([raw['skill_id'], raw['name'], raw['description'], *raw['tags']]).casefold()
            if input_format and input_format not in metadata:
                continue
            hits = sorted(token for token in tokens if token in metadata)
            exact = query in {raw['skill_id'].casefold(), raw['load_name'].casefold()}
            if exact:
                rank, kind = 0, 'exact'
            elif registered and alias:
                rank, kind, hits = 1, 'task_alias', alias
            elif output_address:
                rank, kind = 2, 'output_mode'
            elif inspection_request and raw['skill_id'] == XLSX_SKILL_ID:
                # A different or unsupported task cannot activate an inspection alias.
                continue
            elif output_mode is not None:
                # A short catalog topic such as "Excel spreadsheet" identifies the
                # skill. An isolated metadata hit inside a longer task does not.
                tags = {tag.casefold() for tag in raw['tags']}
                if (not tokens or not tokens <= tags
                        or tokens.intersection(QUERY_INPUT_FORMATS) - {'xlsx'}):
                    continue
                rank, kind = 2, 'metadata'
            elif hits or capability:
                if registered and not capability and len(hits) != len(tokens):
                    continue
                rank, kind = 2, 'adapter' if capability else 'metadata'
            else:
                continue
            candidates.append((rank, -len(hits), raw['skill_id'], hits, kind))
        candidates.sort(key=lambda value: value[:3])
        result = []
        # Only matched rows re-read full source bytes, rather than N full snapshot reads.
        for _, _, skill_id, hits, kind in candidates:
            row = self.lookup(skill_id, snapshot_id=snapshot_id)
            if row['status'] != 'available' or row['temperature'] == 'cold' and not include_cold:
                continue
            row['matched_terms'] = hits
            row['match_kind'] = kind
            if output_mode is not None or kind == 'task_alias':
                row['matched_output_mode'] = output_mode or mode
            result.append(row)
            if len(result) == limit:
                break
        return {'snapshot_id': snapshot_id, 'kind': 'suggestion_only',
                'candidates': result,
                'reason': 'matched' if result else 'no_adapter' if capability or output_mode else 'no_match'}

    def materialize(self, destination, snapshot_id=None):
        snapshot_id, document = self._document(snapshot_id)
        if snapshot_id is None:
            raise ValueError('no snapshot to materialize')
        destination = _absolute(destination)
        if destination.exists():
            raise ValueError('materialization destination must be new')
        destination.parent.mkdir(parents=True, exist_ok=True)
        entries = []
        with tempfile.TemporaryDirectory(prefix='skill-home-', dir=destination.parent) as temporary:
            stage = Path(temporary) / 'skills'
            stage.mkdir()
            for source in document['entries']:
                row = self.lookup(source['skill_id'], snapshot_id=snapshot_id)
                if row['status'] in {'corrupt', 'stale'}:
                    raise ValueError('skill changed before materialization')
                if row['status'] != 'available' or row.get('dynamic'):
                    continue
                local = stage / row['skill_id']
                local.mkdir(parents=True)
                (local / 'SKILL.md').write_bytes(_read(row['skill_path']))
                (local / 'SKILL.md').chmod(0o400)
                result = dict(row, skill_path=str(destination / row['skill_id'] / 'SKILL.md'))
                if row.get('script_sha256'):
                    (local / 'scripts').mkdir()
                    helper = local / 'scripts/xlsx_read.py'
                    helper.write_bytes(_read(Path(row['skill_path']).parent / 'scripts/xlsx_read.py'))
                    helper.chmod(0o400)
                    result['script_path'] = str(destination / row['skill_id'] / 'scripts/xlsx_read.py')
                entries.append(result)
            os.rename(stage, destination)
        return {'snapshot_id': snapshot_id, 'materialized_path': str(destination), 'entries': entries}
