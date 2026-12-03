import hashlib
from pathlib import Path
import shutil

import pytest

XLSX_FIXTURE = Path(__file__).parent / 'fixtures/skills/productivity/xlsx'
XLSX_REVIEWED_HELPER_SHA256 = '5f8dc99437e4b65d72cac4f99ef25d383b477926d5ae31e0e8aae6fa3266d935'


def copy_xlsx_skill(destination, *, reviewed_noqa=False):
    shutil.copytree(XLSX_FIXTURE, destination)
    if reviewed_noqa:
        helper = destination / 'scripts/xlsx_read.py'
        original = helper.read_bytes()
        exception_line = b'    except Exception as exc:\n'
        assert original.count(exception_line) == 1
        reviewed = original.replace(exception_line, b'    except Exception as exc:  # noqa: BLE001\n')
        assert hashlib.sha256(reviewed).hexdigest() == XLSX_REVIEWED_HELPER_SHA256
        helper.write_bytes(reviewed)


def catalog_type():
    from rpe_harness.skill_catalog import SkillCatalog
    return SkillCatalog


def skill(root, name='xlsx', description='Excel CSV spreadsheet', relative='productivity/xlsx'):
    path = root / relative / 'SKILL.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'---\nname: {name}\ndescription: {description}\nmetadata:\n  hermes:\n    tags: [xlsx, csv]\n---\n# Guide\n')
    return path


def test_sync_change_delete_and_historical_snapshot(tmp_path):
    source = tmp_path / 'source'
    path = skill(source)
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    first = catalog.sync(source)
    assert first['added'] == ['productivity/xlsx']
    entry = catalog.lookup('productivity/xlsx')
    assert entry['skill_sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert catalog.sync(source)['snapshot_id'] == first['snapshot_id']
    path.write_text(path.read_text().replace('Excel CSV', 'Changed CSV'))
    second = catalog.sync(source)
    assert second['changed'] == ['productivity/xlsx']
    assert catalog.lookup('productivity/xlsx', snapshot_id=first['snapshot_id'])['status'] == 'stale'
    path.unlink()
    assert catalog.sync(source)['removed'] == ['productivity/xlsx']
    with pytest.raises(KeyError):
        catalog.lookup('productivity/xlsx')


def test_cold_query_survives_restart_and_unknown_has_no_adapter(tmp_path):
    root = tmp_path / 'skills'
    skill(root)
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    catalog.set_temperature('productivity/xlsx', 'cold')
    reopened = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    assert reopened.query('Excel', input_format='xlsx')['candidates'][0]['temperature'] == 'cold'
    assert reopened.query('Excel', include_cold=False)['candidates'] == []
    assert reopened.query('JSON whitespace', capability='json.normalize')['reason'] == 'no_adapter'


def test_sheet_inventory_search_is_advisory_and_recognizes_the_archived_adapter(tmp_path):
    source = tmp_path / 'skills'
    copy_xlsx_skill(source / '.archive/xlsx')
    skill(source, 'browser-tabs', 'List and enumerate browser tabs', 'web/browser-tabs')
    skill(source, 'excel-styling', 'Create and format Excel worksheets', 'office/excel-styling')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    for request in ('列出这个工作簿里的所有工作表', '这个电子表格都有哪些页签？',
                    '工作表分别叫什么名字', 'enumerate worksheet tabs'):
        result = catalog.query(request)
        assert result['kind'] == 'suggestion_only'
        top = result['candidates'][0]
        assert top['skill_id'] == 'productivity/xlsx'
        assert top['match_kind'] == 'task_alias'
        assert top['executable'] is False
        assert top['temperature'] == 'cold'
    assert catalog.query('工作表分别叫什么名字', include_cold=False)['candidates'] == []
    assert catalog.query('工作表分别叫什么名字', input_format='pdf')['candidates'] == []
    assert catalog.query('工作表分别叫什么名字', capability='json.normalize')['candidates'] == []
    assert catalog.query('browser-tabs')['candidates'][0]['skill_id'] == 'web/browser-tabs'
    assert catalog.query('Excel')['candidates'][0]['match_kind'] == 'metadata'


def test_sheet_inventory_search_requires_supported_intent_and_identifiable_skill_bytes(tmp_path):
    source = tmp_path / 'skills'
    copy_xlsx_skill(source / 'productivity/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    catalog.trust_adapter('productivity/xlsx')
    for request in ('列出浏览器里的所有标签页', '列出数据库中的表名', '把工作表改名',
                    '列出工作簿里的所有工作表，再删除空表', '明天会不会下雨'):
        assert catalog.query(request)['candidates'] == []
    helper = source / 'productivity/xlsx/scripts/xlsx_read.py'
    helper.write_bytes(helper.read_bytes() + b'\n# modified helper\n')
    assert catalog.query('列出工作簿里的工作表')['candidates'] == []
    catalog.sync(source)
    assert catalog.query('列出工作簿里的工作表')['candidates'] == []


def test_sheet_inventory_search_scopes_tab_names_to_a_workbook_and_complete_request(tmp_path):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)

    for query in ('请问《一季度 销售.xlsx》里面有哪几张表？', 'How many worksheets are in Q4.xlsx?',
                  '电子表格底部的标签各叫什么名字？', 'What sheets does this workbook contain?'):
        row = catalog.query(query)['candidates'][0]
        assert (row['skill_id'], row['match_kind'], row['executable']) == (
            'productivity/xlsx', 'task_alias', False)
    assert catalog.query('What are the tab names?', input_format='xlsx')['candidates'][0][
        'match_kind'] == 'task_alias'
    for query in ('What are the tab names?', 'Which browser tabs are in the list?',
                  'List worksheets in Q4.xlsx and send the file', 'List Excel sheet names and formulas',
                  '不要修改工作表名字', '请列出“演示.pdf”里的页签', 'List the sheets in sales.xlsx.csv'):
        assert catalog.query(query)['candidates'] == [], query


def test_read_only_alias_identifies_one_contract_output_without_granting_trust(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    queries = {
        'sheets': ('What are the names of the tabs in forecast.xlsx?', '请抄给我工作簿里的各个页签名称。'),
        'rows': ('Read the values from each row of the active worksheet.', '请按行展示这个Excel表格的原始数据。'),
        'formulas': ('Show the formulas with their cell addresses and cached values in the workbook.',
                     '列出这个工作簿中现有的公式原文和单元格位置，不用重新计算。'),
    }
    for mode, requests in queries.items():
        for query in requests:
            result = catalog.query(query)
            assert result['kind'] == 'suggestion_only'
            first = result['candidates'][0]
            assert (first['skill_id'], first['match_kind'], first['matched_output_mode'], first['executable']) == (
                'productivity/xlsx', 'task_alias', mode, False)
            wrong = 'formulas' if mode == 'rows' else 'rows'
            assert catalog.query(query, output_mode=wrong)['candidates'] == []
    assert 'matched_output_mode' not in catalog.query('Excel')['candidates'][0]
    assert catalog.query('xlsx')['candidates'][0]['match_kind'] == 'exact'
    assert catalog.query('')['candidates'] == []


def test_inspection_does_not_substitute_reading_for_analysis_mutation_or_other_objects(tmp_path):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    unsupported = (
        '请列出工作簿中的公式，并重新计算它们。', 'Check the formulas in this workbook for errors.',
        'Show me just the rows where revenue exceeds 100 in this spreadsheet.',
        'Read the first 12 rows of the worksheet.', '列出所有工作表的每一行数据。',
        'Show all browser tabs and their titles.', 'Show the rows in a SQL database table.',
        'Print the worksheet as a screenshot.', '列出 Excel 的工作表名称和行数据。',
        'Read the contents of A1:B3 in the ledger worksheet.', 'Show worksheet names and then translate them.',
    )
    for query in unsupported:
        assert catalog.query(query)['candidates'] == [], query
        assert catalog.query(query, input_format='xlsx')['candidates'] == [], query


def test_outer_object_and_requested_deliverable_precede_names_and_format_hints(tmp_path):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    for query in (
        'Show the entries in a SharePoint list named "Excel Inventory".',
        'Print the JSON schema fields for the object called "workbook".',
        'List the headings on this geography worksheet.',
        '这个网站的栏目叫《工作表》，请展示它的标签。',
        '不要列出工作表名称，我想分析跨表引用关系。',
        '给我这个工作表中每个公式的计算结果。', '显示工作簿中所有页签的名称，再为它们加上前缀。',
    ):
        for fmt in (None, 'xlsx'):
            assert catalog.query(query, input_format=fmt)['candidates'] == [], query
    for query in ('请列出工作簿里的公式和上次保存的计算值，不用重算。',
                  'Read formulas and cached results in "region sales.xlsx".'):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == 'formulas'


def test_whole_sheet_rows_can_include_headers_but_projection_and_subsets_cannot(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for query in ('Read the data rows on the Q4 sheet, including its original header.',
                  'Read every row of this worksheet, starting with the headings.',
                  '按行读取工作表数据，保留原始表头。'):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == 'rows'
    for query in (
        'Read only the column headings in the active worksheet.',
        'Read the rows of a Parquet dataset exported from a worksheet.',
        'List the sheets and give the value of $C$3 from every one.',
        'Only list the visible worksheets in my workbook.',
        'Which tabs are red in the workbook? Only return the red tabs.',
        '给我工作簿中蓝色标签的名字。', '请告诉我有哪些工作表相互依赖。',
    ):
        for fmt in (None, 'xlsx'):
            assert catalog.query(query, input_format=fmt)['candidates'] == [], query


def test_inspection_scope_accepts_native_fields_and_rejects_extra_request_fragments(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    examples = (
        ('sheets', '列出附件工作簿的页签名称', '，按原顺序给我。', '，另附它们的归档资格。'),
        ('rows', 'Read the rows in the active worksheet', ', including blank entries.',
         ', plus the eligibility of each order for reimbursement.'),
        ('formulas', 'Return the formulas in the workbook', ' and their stored cell addresses.',
         ' and the business rationale for each expression.'),
    )
    for mode, request, native_fields, extra_task in examples:
        for suffix in ('', native_fields):
            result = catalog.query(request + suffix)['candidates']
            assert result[0]['matched_output_mode'] == mode
        for suffix in (extra_task, native_fields + extra_task):
            assert catalog.query(request + suffix, input_format='xlsx')['candidates'] == []
    for query in ('Show the signed-off departments associated with each formula in the workbook.',
                  '从工作簿里只筛符合财务标准的记录。', '显示两份工作簿之间公式的位置变化。',
                  '列出这本工作簿里通过采购审批的页签。',
                  'Read the current rows in the worksheet except the records already fulfilled.'):
        assert catalog.query(query, input_format='xlsx')['candidates'] == [], query
    assert catalog.query('读取工作表中的所有行，连表头一起，不要跳过空行。')[
        'candidates'][0]['matched_output_mode'] == 'rows'


@pytest.mark.parametrize(('mode', 'query'), (
    ('sheets', '逐页报出所附 Excel 的名称以及已保存的合并坐标。'),
    ('sheets', '从已上传工作簿读出每页原名和冻结点，不必调整任何设置。'),
    ('sheets', 'Enumerate worksheet titles in the attached Excel file; include each used-area address exactly as stored.'),
    ('sheets', '附上的 xlsx 中有多少张工作表？请把名称逐一写出，次序照原文件。'),
    ('sheets', 'Return all sheet names from the uploaded workbook, including saved protection and merged-cell metadata.'),
    ('rows', '附件 xlsx 只读一次：把“交接”页的单元格原值逐行列出，空位留空。'),
    ('rows', 'From the attached Excel workbook, show raw records from the Ledger sheet. Include its heading row and retain all blank cells.'),
    ('rows', '给我所附工作簿当前工作表的完整二维值；顺序保持文件里的样子。'),
    ('rows', 'Return every row from the active worksheet in this supplied XLSX. Keep the headers and the original cell values.'),
    ('rows', '请读取已上传 Excel 的“配件”页全部行，首行表头和原本空格都照录。'),
    ('rows', 'I have attached an XLSX file. Copy out all stored rows from its Data worksheet without changing the table.'),
    ('formulas', '对附件 Excel 做只读检查：所有公式原文、工作表名和格子地址逐条给我，缓存有就一并列出。'),
    ('formulas', 'Read all formula cells in the uploaded workbook. Include each formula string, its worksheet and its address, plus any saved cached value.'),
    ('formulas', '把已提供工作簿的每个公式表达式连同位置列成清单，保留已有计算缓存即可。'),
    ('formulas', 'For the attached XLSX, enumerate existing formulas and their cell references; use stored values and do not refresh calculations.'),
    ('formulas', '我要附件 xlsx 活动页原有的全部公式，页名、单元格和保存的结果一起原样显示。'),
    ('formulas', 'Show the saved formula text and location for every formula in the attached workbook; no recalculation is needed.'),
))
def test_inspection_composes_native_fields_sources_and_representation(tmp_path, mode, query):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    candidates = catalog.query(query)['candidates']
    assert candidates and candidates[0]['matched_output_mode'] == mode


@pytest.mark.parametrize(('mode', 'query'), (
    ('sheets', 'Show the names of all worksheets in the attached Excel workbook, '
     'along with their saved dimensions.'),
    ('sheets', 'From the provided workbook, return the complete sheet inventory '
     'with names and saved protection flags.'),
    ('sheets', '我只需要附件 Excel 的完整页签清单，每页原来保存的冻结窗格也一起显示。'),
    ('sheets', '请读取随附的 xlsx，给出所有页签名和已有合并区域的地址。'),
    ('sheets', 'List worksheet names in the supplied workbook, along with their '
     'stored protection states and merged-cell ranges.'),
    ('sheets', '随附的工作簿，请显示每张工作表原先保存的冻结窗格及合并区域地址。'),
    ('rows', 'Please show every raw row from the Returns tab of the attached Excel file; '
     'leave all original cell values unchanged.'),
    ('rows', "Read every row of the supplied XLSX's Ledger worksheet. "
     'Keep the source headings and blank cells in their original places.'),
    ('rows', '新上传的工作簿里，“回执”页全部单元格原值逐行给我，编号按原值保留。'),
    ('rows', '请把已附 Excel 的“交付”页所有原始行读出来，表头和空格位置都照原样保留。'),
    ('rows', 'Read all raw rows from the attached workbook. Leave the blank cells '
     'in their original positions and retain the source headers.'),
    ('rows', '请读取随附工作簿的全部原始行，编码和空单元格位置按原样保留。'),
    ('formulas', '请读取随附工作簿的现有公式清单，单元格地址和保存过的结果一并列出，'
     '没有缓存就留空。'),
    ('formulas', '我会自己核算，请原样显示已附 xlsx 里的所有公式表达式、页名及位置。'),
    ('formulas', '请列出随附工作簿的全部公式，页名、格子地址及原先保存的计算结果一起显示，'
     '未存缓存时用空值表示。'),
))
def test_native_field_groups_keep_source_state_and_representation_roles(tmp_path, mode, query):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    candidates = catalog.query(query)['candidates']
    assert candidates and candidates[0]['matched_output_mode'] == mode, query
    assert candidates[0]['executable'] is False


@pytest.mark.parametrize('query', (
    'Read the rows in the attached workbook; leave only approved records unchanged.',
    'Read the rows in the attached workbook; leave reimbursement eligibility unchanged.',
    'Read the rows in the attached workbook and calculate identifier values.',
    '请读取随附工作簿的全部原始行，编号重新计算后保留。',
    '请读取随附工作簿的全部原始行，把空格位置移到最前面。',
    '请读取随附工作簿的全部原始行，添加审批编号。',
    '请读取随附工作簿的工作表名，然后冻结窗格。',
    'List worksheet names in the supplied workbook and change protection flags.',
    'List only worksheets with saved protection flags in the attached workbook.',
    '请列出随附工作簿中已有合并区域的那些页签名。',
    '请读取随附工作簿的公式，保存过的结果重新计算。',
    '请读取随附工作簿的公式，没有缓存就计算一个结果。',
    '请读取随附工作簿的公式，解释保存过的结果。',
    '我会自己核算，请显示随附工作簿里的公式，然后写回结果。',
))
def test_native_field_group_normalization_preserves_predicates_and_actions(tmp_path, query):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    assert catalog.query(query)['candidates'] == [], query


@pytest.mark.parametrize('query', (
    '请读取随附工作簿的全部原始行，给所有行编号。',
    '请读取随附工作簿的全部原始行，把所有行编码。',
    '没有随附工作簿，请显示所有工作表名。',
    '未提供随附的 xlsx，请显示所有页签名。',
    '没有已附 Excel，请显示所有工作表名。',
    'The attached workbook is unavailable. List all worksheet names.',
    '请列出附件工作簿所有工作表的名称和密码明文。',
    'The provided attachment is JSON with a worksheets array. '
    'Return the worksheet names from that array.',
))
def test_complete_source_negation_and_identifier_actions_remain_unsupported(tmp_path, query):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    assert catalog.query(query)['candidates'] == [], query


@pytest.mark.parametrize('query', (
    '附件工作簿的密码明文和工作表名都列给我。',
    '附件工作簿的密码明文、工作表名都列给我。',
))
def test_unknown_fields_before_the_native_output_are_not_source_preludes(tmp_path, query):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    assert catalog.query(query)['candidates'] == [], query


@pytest.mark.parametrize(('mode', 'query'), (
    ('sheets', '附件 Excel 的页签清单请完整返回，已有的表格名称、区域和定义名称也一并读出来。'),
    ('sheets', '随附工作簿请按原顺序列出全部工作表名称，原有行列数和图表数量也显示出来。'),
    ('sheets', '请读取已经上传的 xlsx，列全工作表名称，同时显示每张表原存的合并区域和冻结窗格。'),
    ('rows', 'Read the complete active worksheet from the provided Excel file as rows, '
     'leaving original cell values and their order unchanged.'),
    ('rows', '附件工作簿已经传好，把当前工作表整页数据按行原样返回，编号原本是文本就保持文本。'),
    ('rows', '读取随附 Excel 中“工单”页的整张原始数据，表头和中间空位均照原位置返回。'),
    ('formulas', 'Read every stored formula in the attached Excel workbook '
     'with its sheet name, cell address and cached value.'),
    ('formulas', 'Show the complete formula inventory of the uploaded workbook, '
     'including worksheet names and cell locations; read any existing caches as saved.'),
    ('formulas', '要做交接，帮我把成本页中公式单元格的坐标和原公式整理成清单。'),
    ('formulas', '附件 xlsx 中公式的表达式、位置和文件里保存的缓存值都给我看一下。'),
))
def test_schema_field_groups_precede_collection_selection(tmp_path, mode, query):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    candidates = catalog.query(query)['candidates']
    assert candidates and candidates[0]['matched_output_mode'] == mode, query
    assert candidates[0]['executable'] is False


@pytest.mark.parametrize('query', (
    "Give the worksheet inventory in the supplied XLSX, with each sheet's name and stored visibility setting.",
    'List worksheet names with their saved business approval status in the attached workbook.',
    'Return all sheet names from the uploaded workbook, including saved protection; then remove the protection.',
    'Read all rows from the attached workbook. Keep only the headers.',
    'Read all rows from the attached workbook and retain only approved records.',
    'Show the saved formulas in the attached workbook; no recalculation is needed, but refresh calculations.',
))
def test_inspection_native_roles_do_not_erase_unsupported_fields_or_actions(tmp_path, query):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    assert catalog.query(query)['candidates'] == []


@pytest.mark.parametrize(('mode', 'query'), (
    ('sheets', '请把附件工作簿的所有工作表名称列出来，并附上原有的合并区域。'),
    ('sheets', 'List every sheet in the attached XLSX by its existing name, together with its saved freeze-pane location.'),
    ('rows', "Read the attached XLSX's Orders sheet into a complete matrix of raw values, preserving blanks."),
    ('rows', 'Show every stored row of the Data worksheet in the uploaded workbook, with the existing heading row.'),
    ('formulas', 'Read the complete formula inventory of the supplied XLSX, including worksheet names, cell addresses and saved cached results.'),
    ('formulas', '从上传的 Excel 里取出每个公式原文及所在位置，已有的缓存结果也一起列出。'),
))
def test_inspection_native_collection_fields_compose_across_clauses(tmp_path, mode, query):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    candidates = catalog.query(query)['candidates']
    assert candidates and candidates[0]['matched_output_mode'] == mode


@pytest.mark.parametrize('query', (
    'The workbook has not been uploaded. Show every stored row from it now.',
    'The workbook has not yet been provided. List its worksheet names.',
    'The XLSX has never been attached. Read all of its formulas.',
))
def test_inspection_requires_available_passive_workbook_source(tmp_path, query):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    assert catalog.query(query)['candidates'] == []


@pytest.mark.parametrize('selection', (
    'only the first row', 'only the first cell', 'just the last record',
    'just the first 3 rows', 'only last 2 cells', 'the first row', 'the last record',
))
def test_inspection_retain_cannot_crop_the_native_collection(tmp_path, selection):
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    assert catalog.query(f'Read all rows from the attached workbook. Retain {selection}.')[
        'candidates'] == []
    for preservation in ('all blank cells', 'all empty rows', 'the original cell values'):
        candidates = catalog.query(
            f'Read all rows from the attached workbook. Retain {preservation}.')['candidates']
        assert candidates and candidates[0]['matched_output_mode'] == 'rows'


def test_workbook_inspection_uses_the_available_source(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)

    for query in (
        'The original workbook is unavailable. Read its rows.',
        'I only have tab-separated text copied from Excel. Read the rows.',
        'I cannot find forecasts.xlsx. Show the worksheet names.',
        '手头只剩一段制表符分隔的文本，之前是 Excel 工作表，请读每行数据。',
        '原工作簿找不到了，请列出工作表名称。',
        'The old CSV export is missing. Read the rows of the attached workbook and sort them.',
        '现有工作簿，找不到旧的 CSV 导出文件。请读工作表的所有行并判断哪些行金额有误。',
    ):
        for options in ({}, {'input_format': 'xlsx'}, {'output_mode': 'rows'}):
            assert catalog.query(query, **options)['candidates'] == [], query
    assert catalog.query('The original workbook is missing. Read its rows.',
                         capability='xlsx.inspect')['candidates'] == []
    for query in (
        'The old CSV export is missing. Read the rows of the attached workbook.',
        "I don't have the old TSV export. Read the rows of the attached workbook.",
        'I cannot find "prior export.tsv". Read the rows of the attached workbook.',
        '找不到旧的 CSV 导出文件。目前附件是工作簿，请读取工作表中的所有行。',
        'For the quarterly meeting, read the rows of the attached worksheet.',
        'Read the rows of the active worksheet for the monthly review.',
        '请读取工作表里的所有行，供月底复核参考。',
    ):
        row = catalog.query(query)['candidates'][0]
        assert (row['matched_output_mode'], row['executable']) == ('rows', False), query
    assert catalog.query('xlsx.inspect', output_mode='rows')['candidates'][0]['match_kind'] == 'output_mode'



def test_source_declarations_do_not_override_missing_inputs_or_extra_actions(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    examples = (
        ('sheets', 'The CSV is just an older copy. I have attached the actual Excel workbook for the audit. '
         'What are its worksheet names?'),
        ('rows', '为了核对纸账，我刚补传了“水费”工作表所在的 Excel 原件。'
         '请给我这张表每一行的数据，之前那份制表符导出不用看。'),
        ('formulas', '昨天发的是 PDF，今天换成了 Excel 工作簿原件。'
         '请列出“维修预算”页里的公式和单元格位置，我要自己核对。'),
        ('rows', 'The XLSX attachment has a tab called Materials. '
         'Could you display its data row by row, header included?'),
        ('sheets', '打包时还带了一份分号分隔的文本，不过我上传给你的是原始 xlsx。'
         '交接说明里要用到这本工作簿的全部页签名，请列一下。'),
    )
    for mode, query in examples:
        first = catalog.query(query)['candidates'][0]
        assert (first['matched_output_mode'], first['executable']) == (mode, False)
    for query in (
        '为了核对纸账，我手里只有“水费”工作表的制表符导出，Excel 原件没拿到。'
        '请给我导出件每一行的数据。',
        'The original workbook is attached. The PDF is provided. Show all worksheet names.',
        'The original workbook is attached. Recalculate its formulas. Show its rows.',
        'The original workbook is attached. Diagnose the formula errors. Show its rows.',
        '现有工作簿。修改附件的公式。给我全部数据行。',
        'The CSV is an older copy. The workbook is attached. '
        'Show its rows and save them as a new CSV.',
    ):
        assert catalog.query(query)['candidates'] == [], query


def test_source_negation_is_local_and_extension_boundaries_remain_literal(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for query in (
        'The workbook is not attached. Show its worksheet names.',
        'No workbook is attached. Show all worksheet names.',
        'I will attach the workbook. Show its worksheet names.',
        'List the worksheet names in "review.pdf" workbook.',
        'List sheets from ledger.xlsx2026.',
        'List sheets from "ledger.xlsx.bak" workbook.',
        '补传了需要删除空行的工作簿。给我全部数据行。',
        '上传给你的是需要排序的工作簿。给我全部数据行。',
        '今天换成了需要修复公式的 Excel 工作簿。请列出全部页签名。',
        'Do not sort. Read the rows of the workbook and remove duplicate records.',
    ):
        assert catalog.query(query, input_format='xlsx')['candidates'] == [], query
    for query in (
        'The workbook was missing. The workbook is attached now. Show its worksheet names.',
        '原工作簿找不到了。现在补传了原始工作簿，请列出全部页签名。',
        'Skip the PDF cover note. The Excel workbook is attached too. Give me its worksheet-name inventory.',
    ):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == 'sheets', query
    assert catalog.query('Do not sort or remove anything. Read the workbook rows.')['candidates'][0][
        'matched_output_mode'] == 'rows'


def test_native_field_modifiers_reuse_source_and_output_grammar(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for mode, query in (
        ('rows', '读取附件 Excel 中名为“采购单”的工作表，把全部原始行连表头一起展示出来。'),
        ('sheets', '这份 Excel 文件有哪几张工作表？把每张表的名字给我。'),
        ('formulas', '只读取这本工作簿中保存的公式表达式和位置，不要重新计算。'),
        ('formulas', '请列出附件 pricing.xlsx 中所有已有公式，并写出各自所在的工作表和单元格。'),
        ('formulas', 'Read the formulas and saved cached values from the attached XLSX file.'),
    ):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == mode
    for query in (
        '请列出附件 pricing.xlsx 中所有已有公式，并写出各自的业务审批人。',
        'Read the formulas and the refund eligibility from the attached XLSX file.',
        '不要筛选记录，把工作表的全部行数据给我，然后删除空行。',
    ):
        assert catalog.query(query)['candidates'] == [], query


def test_request_objects_are_separate_from_context_and_native_field_continuations(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for mode, query in (
        ('sheets', '同事说这个 Excel 里有几张明细页，请读出实际存在的全部工作表名称。'),
        ('sheets', '做交接记录要用，请从左到右列出这本 Excel 工作簿的所有页签名称。'),
        ('sheets', 'I do not need the data yet. Which worksheets are present in this XLSX attachment? '
         'Give me their names.'),
        ('formulas', '把这份工作簿里保存的公式表达式逐条显示出来，每条带上工作表名和格子位置。'),
        ('formulas', 'Show which cells contain formulas in this XLSX and include the actual formula '
         'text beside each address.'),
        ('rows', '我在核实导入前的数据，要查看 xlsx 附件中“到货明细”这一页的全部原始行和列。'),
    ):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == mode, query
    for query in (
        'The input is PDF. Show all workbook sheet names.',
        'Resize the photograph. Read every row of the attached workbook.',
        'Compress the workbook. Read every row of the attached workbook.',
        '压缩工作簿。读取所有行。',
        'The finance team needs reimbursement eligibility. Read every row of the attached workbook.',
        'Send an email to the vendor. Read every row of the attached workbook.',
        '请从右到左列出这本工作簿的所有页签名称。',
        'List the formulas and the names of all worksheets in this workbook.',
    ):
        assert catalog.query(query)['candidates'] == [], query


def test_active_sheet_locator_and_supplied_workbook_registration_purpose(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for mode, query in (
        ('rows', '读取这本 Excel 当前选中的工作表，给我它的完整行数据和表头。'),
        ('sheets', '要登记供应商交来的 xlsx，请依次显示其中所有工作表的名字。'),
    ):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == mode
    for query in (
        '读取这本 Excel 当前选中的工作表，只给我未审批的行数据。',
        '要登记供应商交来的 xlsx，请修改工作表名字。',
        'Compress the workbook. Read every row of the attached workbook.',
        '压缩工作簿。读取所有行。',
    ):
        assert catalog.query(query)['candidates'] == [], query


def test_native_output_roles_distinguish_fields_purpose_and_restrictions(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for mode, query in (
        ('sheets', 'Read the worksheet names from the attached workbook and show them '
         'in the order they appear.'),
        ('sheets', 'I want to know what is in this XLSX before opening a sheet. '
         'Give me every worksheet title.'),
        ('sheets', '请给这份 Excel 附件做一个工作表名称清单，包含文件里的每张工作表。'),
        ('rows', 'Read the active sheet of this XLSX into a list of rows with the cell values unchanged.'),
        ('formulas', '读取附件 Excel 中的公式清单，列明公式内容、工作表名和单元格地址。'),
    ):
        first = catalog.query(query)['candidates'][0]
        assert (first['matched_output_mode'], first['executable']) == (mode, False), query
    for query in (
        'Read the worksheet names and show them in reverse order in the workbook.',
        'Read the first 3 rows with the cell values unchanged in the attached workbook.',
        'Read all rows with reimbursement eligibility from the attached workbook.',
        'Read all rows of this workbook and give me the worksheet names.',
        'Read the formulas and give all worksheet names with cell addresses in this workbook.',
        'List all worksheet names and then the formula expressions in this workbook.',
        'Compress the workbook. Read every row of the attached workbook.',
        'The input is PDF. Show all workbook sheet names.',
    ):
        assert catalog.query(query)['candidates'] == [], query


def test_sheet_metadata_is_complete_read_only_inventory_not_a_predicate_or_edit(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for query in (
        '请读取附件 xlsx 的工作表名称，以及各表中现有的合并单元格区域。',
        'List worksheet names with their freeze panes and chart counts in this workbook.',
        "Show the workbook's defined names and named-table ranges.",
        'List worksheet names and protection states in the workbook.',
        'Show the used range of each worksheet in the workbook.',
    ):
        first = catalog.query(query)['candidates'][0]
        assert (first['matched_output_mode'], first['executable']) == ('sheets', False), query
    for query in (
        '只列出有合并区域的工作表名称。附件是 Excel。',
        'Read all worksheets with merged ranges in the workbook.',
        'List only worksheets with chart counts in this workbook.',
        '先合并单元格区域，再列出工作表名。附件是 Excel。',
        'Read worksheet names and unmerge merged ranges in this workbook.',
        'Read worksheet names and render charts in this workbook.',
    ):
        assert catalog.query(query)['candidates'] == [], query


def test_actual_source_negation_and_sequenced_extra_task_boundaries(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for query in (
        'A photograph of a handwritten worksheet is attached. Read its row entries from the photo.',
        '文件还没传成功，现在没有可用的 xlsx，先告诉我那本工作簿里有哪些工作表。',
        'Display every row of the Orders sheet in this XLSX in descending invoice-number order.',
        '查看附件工作簿，先列出所有工作表名称，再把各张表里的全部公式都列出来。',
        'Compress the workbook. Read all worksheet rows.',
    ):
        assert catalog.query(query)['candidates'] == [], query
    for mode, query in (
        ('rows', '我不需要排序或统计，只查看附件 Excel 的“收件登记”表，请逐行显示其中全部原始数据。'),
        ('rows', '我已上传 xlsx，请把它当前活动工作表的行数据完整读出来，不改变任何单元格值。'),
        ('formulas', '请查看我上传的 Excel，把已有公式的内容连同工作表名和所在单元格全部列出。'),
    ):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == mode, query


def test_relative_value_order_and_unattached_source_fail_closed_until_provided(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for query in (
        '读取附件 Excel 的“采购”表，先按单价从低到高排好，再显示全部记录。',
        'I have not attached the Excel workbook yet. Please tell me its worksheet names anyway.',
        'I have not attached the actual workbook. I will attach the workbook later. List its sheets.',
    ):
        assert catalog.query(query)['candidates'] == [], query
    for query in (
        'I have not attached the Excel workbook yet. I have now attached the actual workbook. '
        'Please list its worksheet names.',
        "I haven't attached the old CSV. The Excel workbook is attached. List its worksheet names.",
    ):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == 'sheets', query
    assert catalog.query('读取附件 Excel 的“采购”表，不要排序，原样显示全部记录。')[
        'candidates'][0]['matched_output_mode'] == 'rows'


def test_source_read_preludes_and_native_value_representation_share_field_roles(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for mode, query in (
        ('rows', 'I need to inspect the Bookings tab in the attached Excel workbook. '
         'Display all of its stored rows, including the heading row.'),
        ('rows', 'I need a direct view of the uploaded Excel file. Return all rows from its active worksheet.'),
        ('rows', '把这个 xlsx 打开时的活动工作表读成完整的行列表，原本的空单元格也留在对应位置。'),
        ('rows', '读取 Excel 工作表里的所有原始行，单元格中存的文本编号也按原样保留。'),
        ('formulas', '请读取这份 Excel 附件中的全部公式记录，带上原有表达式、工作表名称和单元格位置。'),
    ):
        first = catalog.query(query)['candidates'][0]
        assert (first['matched_output_mode'], first['executable']) == (mode, False), query
    for query in (
        'I need to inspect the Bookings tab in the attached workbook. Display its rows in descending order.',
        'Read the rows from this workbook with the reimbursement eligibility of each record.',
        '只给我 Excel 工作表中文本编号这一列的行数据。',
        'Compress the workbook. Display all of its stored rows.',
    ):
        assert catalog.query(query)['candidates'] == [], query


def test_unknown_action_between_source_reading_and_output_is_not_discarded(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for prefix, extra in (
        ('I need to inspect the Bookings tab in the attached workbook.', 'Assess reimbursement eligibility.'),
        ('Read the attached workbook.', 'Assess reimbursement eligibility.'),
        ('读取附件工作簿。', '评估每个客户的退款资格。'),
    ):
        query = prefix + ' ' + extra + ' Display all its rows.'
        assert catalog.query(query)['candidates'] == [], query
    for query in (
        'I need to inspect the Bookings tab in the attached workbook. Display all its rows.',
        'Read the attached workbook. For my monthly review. Display all its rows.',
    ):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == 'rows'


def test_named_sheet_complete_reads_and_native_inventory_continuations(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for mode, query in (
        ('formulas', '请把已附 Excel“分摊”页中现存的公式表达式及位置原样读出，勿重新计算。'),
        ('sheets', '读取新上传的 xlsx，把整份页签目录给我即可。'),
        ('formulas', '附件是原始 xlsx，我要完整的公式清单，给出原文和位置就行。'),
        ('formulas', '读取附件工作簿里所有公式，附上各公式所在页和单元格地址，保存的缓存值也带上。'),
        ('rows', '附件 Excel 的“批次”页需要完整抄出，连第一行和中间空格子一起保留。'),
        ('sheets', '清点随附工作簿各个工作表的名称，照文件中既有的排列呈现。'),
    ):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == mode, query
    for query in (
        '请上传 xlsx，并列出工作表名称。',
        '附件 Excel 的“批次”页需要完整抄出，但只要未审批记录。',
        '读取附件工作簿里所有公式，附上各公式的业务审批人。',
        '清点工作簿各个工作表的名称，按字母倒序排列。',
        'Read the attached workbook. Assess reimbursement eligibility. Show all rows.',
    ):
        assert catalog.query(query)['candidates'] == [], query


def test_alternate_image_source_unprovided_workbook_and_formula_column_scope(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for query in (
        'The attachment is a screenshot of Excel. Give me every stored formula from the pictured workbook.',
        '附件是 Excel 的截图，请读出画面中所有公式。',
        '没有提供工作簿，先凭空写出其所有页签名吧。',
        'Read only the formulas in column D of the uploaded workbook.',
        'Read the formulas in D:D from the uploaded workbook.',
    ):
        assert catalog.query(query)['candidates'] == [], query
    for mode, query in (
        ('formulas', 'The screenshot is just a reference. I attached the actual XLSX workbook. '
         'Read all its formulas with their cell references.'),
        ('sheets', 'The old screenshot is missing. The actual workbook is attached. '
         'List all worksheet names.'),
        ('sheets', '没有提供工作簿。现在已附上实际工作簿，请列出所有工作表名称。'),
        ('formulas', 'Read all the formulas from the uploaded workbook and their cell references.'),
    ):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == mode, query

@pytest.mark.parametrize(('mode', 'query'), (
    ('sheets', '请查看这份 xlsx 中所有工作表的名称和使用区域，方便我了解文件结构。'),
    ('sheets', 'The attached workbook is for our training course. Please show the complete set of worksheet names it contains.'),
    ('sheets', 'Please read out every worksheet title from this XLSX, starting at the leftmost tab and following the existing order.'),
    ('sheets', '给我附件工作簿里完整的工作表名称列表，可见和隐藏的工作表都算。'),
    ('sheets', '把这个 Excel 所含的页签名完整抄出来，我要填交接单。'),
    ('sheets', 'For each worksheet in this workbook, show its name and used cell range. I need an overview of the attached file.'),
    ('sheets', '附件里的 csv 是过期备份，本次以新上传的 Excel 为准。请列出这个 Excel 的全部工作表名称。'),
    ('sheets', '附件工作簿已经传上来了，这一步只看它有哪些工作表，不读各表内容，请列全表名。'),
    ('sheets', '请查看上传的工作簿，列出所有工作表名称，以及文件中已有的定义名称和各自的引用内容。'),
    ('sheets', 'For every worksheet in the attached XLSX, show its name and the cell range it occupies.'),
    ('sheets', '请读取附件 Excel 的全部工作表名称，并列出每张表已有的合并区域地址。'),
    ('rows', '附件是 Excel。请原样读取“发件”页全部行，像文本编号 0026 这样的值不要转换。'),
    ('rows', 'The PDF is just a cover letter. Use the accompanying XLSX and display all rows on its Measurements tab.'),
    ('rows', '压缩前的原 Excel 附在这里，另一个 txt 只是备注。请展示 Excel 中“发票明细”这一页的全部原始行。'),
    ('rows', '请把附件 xlsx 中“库存调拨”工作表的完整原始数据逐行展示，包括最上面的表头。'),
    ('rows', '读取我上传的 Excel 当前活动表，把每一行原本存的值完整返回，空单元格的位置也保留。'),
    ('rows', 'For the Visitors tab in the attached XLSX, present the complete original rows, starting with the header.'),
    ('rows', '核对回访记录时要用，请读取附件 Excel 的“回访”页全部行，像文本编号 0012 这样的内容保持原值。'),
    ('formulas', '把附件工作簿中的公式以及各自保存的缓存结果列出来，文件没保存结果的地方留空即可。'),
    ('formulas', '我想了解费用怎么算的，请先显示 xlsx 的“配送费”工作表里现存的全部公式及其位置。'),
    ('formulas', '这份工作簿只需读公式和保存过的结果，没有缓存的结果就用空值表示，不要重新计算。'),
    ('formulas', '请从 Excel 附件中读取所有现有公式，把公式原文、所在表名及单元格编号一起给我。'),
    ('formulas', '我已经附上工作簿，请读取“结算规则”页中原有的所有公式，列出它们的写法及地址。'),
    ('formulas', 'I will review the math myself. From this attached Excel workbook, give me each saved formula and where it is located.'),
    ('formulas', '请直接读附件 xlsx 中的公式和已有缓存，没存过计算结果的公式就把缓存留空。'),
    ('formulas', '请把上传的 Excel 中每一条现有公式都读出来，并注明工作表和单元格地址。'),
))
def test_native_field_role_composition_covers_disclosed_remaining_requests(tmp_path, mode, query):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    candidates = catalog.query(query)['candidates']
    assert candidates and candidates[0]['matched_output_mode'] == mode, query
    assert candidates[0]['executable'] is False


def test_complete_visibility_coverage_and_native_fields_do_not_grant_extra_outputs(tmp_path):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    for query in (
        'List all worksheet names, both visible and hidden worksheets, in the attached workbook.',
        '把附件 Excel 各张工作表的名称、原有冻结窗格和保护标记原样列出。',
        '读取上传的 Excel，返回各页名称和已保存的保护状态。',
    ):
        assert catalog.query(query)['candidates'][0]['matched_output_mode'] == 'sheets'
    for query in (
        'List all worksheet names and report each worksheet visibility state in the workbook.',
        '给我附件工作簿里完整的工作表名称列表，可见和隐藏的工作表都算，并注明各自可见状态。',
        '请列出附件工作簿的工作表名称和保护状态和各自的引用内容。',
        '请列出附件工作簿的工作表名称和保护状态地址。',
        'Present all rows in the attached workbook, retaining only the first 3 rows.',
        'Present all rows in the attached workbook, retaining only the last 3 rows.',
        '给我工作簿工作表名称，并注明各自业务审批人。',
        '我想了解公式是否正确，请显示工作簿中所有公式。',
    ):
        assert catalog.query(query)['candidates'] == [], query


@pytest.mark.parametrize('query', (
    'Please list all worksheet names; set their order in the workbook.',
    'Please list all worksheet names and set each title in the workbook.',
    '我想了解并总结费用结构，请显示工作簿中所有公式。',
    '我想了解费用怎么算的并解释原因，请显示工作簿中所有公式。',
))
def test_collection_noun_and_understanding_context_do_not_hide_actions(tmp_path, query):
    root = tmp_path / 'source'
    copy_xlsx_skill(root / '.archive/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    assert catalog.query(query)['candidates'] == [], query


def test_output_mode_selects_only_registered_compatible_skill(tmp_path):
    from rpe_harness.skill_inspection import MODES
    source = tmp_path / 'source'
    copy_xlsx_skill(source / '.archive/xlsx')
    skill(source, 'excel-guide', 'Excel sheets rows formulas inventory', 'docs/excel-guide')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    snapshot = catalog.sync(source)['snapshot_id']

    assert {row['skill_id'] for row in catalog.query('Excel')['candidates']} == {
        'productivity/xlsx', 'docs/excel-guide'}
    for mode in MODES:
        result = catalog.query('Excel', input_format='xlsx', capability='xlsx.inspect', output_mode=mode)
        assert result['kind'] == 'suggestion_only'
        assert [(row['skill_id'], row['matched_output_mode'], row['executable'])
                for row in result['candidates']] == [('productivity/xlsx', mode, False)]
    for query in ('', 'sheets', 'xlsx.inspect'):
        assert catalog.query(query, output_mode='sheets')['candidates'][0]['match_kind'] == 'output_mode'
    for query, options in (
        ('xlsx', {'input_format': 'csv'}), ('xlsx', {'capability': 'tabular.deduplicate'}),
        ('docs/excel-guide', {}), ('xlsx', {'include_cold': False}), ('unrelated-keyword', {}), ('rows', {}),
        ('Sort the rows of this Excel workbook by amount.', {}), ('Excel CSV', {}),
        ('List Excel worksheet names and delete the first', {'capability': 'xlsx.inspect'}),
    ):
        assert catalog.query(query, output_mode='sheets', **options)['candidates'] == []
    assert catalog.query('列出工作表名字', output_mode='rows')['candidates'] == []
    assert catalog.query('Excel spreadsheet', output_mode='sheets')['candidates'][0]['skill_id'] == 'productivity/xlsx'
    with pytest.raises(ValueError, match='unknown xlsx.inspect output mode'):
        catalog.query('Excel', output_mode='chart')

    catalog.trust_adapter('productivity/xlsx')
    assert catalog.query('Excel', output_mode='sheets')['candidates'][0]['executable'] is True
    helper = source / '.archive/xlsx/scripts/xlsx_read.py'
    helper.write_bytes(helper.read_bytes() + b'\n# changed after trust\n')
    assert catalog.query('Excel', output_mode='sheets', snapshot_id=snapshot)['candidates'] == []
    catalog.sync(source)
    assert catalog.query('Excel', output_mode='sheets')['candidates'] == []


def test_duplicate_declared_names_use_paths_and_symlink_is_unavailable(tmp_path):
    root = tmp_path / 'skills'
    skill(root, relative='a/xlsx')
    skill(root, relative='b/xlsx', description='Different Excel')
    link = root / 'linked/SKILL.md'
    link.parent.mkdir()
    link.symlink_to(root / 'a/xlsx/SKILL.md')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    assert catalog.lookup('a/xlsx')['load_name'] == 'a/xlsx'
    assert catalog.lookup('b/xlsx')['load_name'] == 'b/xlsx'
    assert catalog.lookup('linked')['status'] == 'symlink'
    assert catalog.lookup('a/xlsx')['adapter_status'] == 'no_adapter'


def test_source_tampering_and_external_capability_does_not_authorize(tmp_path):
    root = tmp_path / 'skills'
    path = skill(root)
    path.write_text(path.read_text().replace('# Guide', 'capabilities: [xlsx.inspect]\n# Guide'))
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    with pytest.raises(ValueError):
        catalog.trust_adapter('productivity/xlsx')
    path.write_text(path.read_text().replace('Excel', 'Wrong'))
    assert catalog.lookup('productivity/xlsx')['status'] == 'stale'


def test_real_xlsx_trust_materialize_and_snapshot_tampering(tmp_path):
    root = tmp_path / 'skills'
    copy_xlsx_skill(root / 'productivity/xlsx')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    snapshot = catalog.sync(root)
    assert catalog.lookup('productivity/xlsx')['adapter_status'] == 'untrusted'
    binding = catalog.trust_adapter('productivity/xlsx')
    assert set(binding) == {'snapshot_id', 'skill_id', 'skill_sha256', 'script_sha256', 'script_path'}
    materialized = catalog.materialize(tmp_path / 'home/skills', snapshot_id=snapshot['snapshot_id'])
    assert (tmp_path / 'home/skills/productivity/xlsx/SKILL.md').read_bytes() == (root / 'productivity/xlsx/SKILL.md').read_bytes()
    assert materialized['entries'][0]['load_name'] == 'xlsx'
    Path(binding['script_path']).chmod(0o600)
    Path(binding['script_path']).write_text('print("wrong")')
    assert catalog.lookup('productivity/xlsx')['status'] == 'corrupt'
    with pytest.raises(ValueError):
        catalog.materialize(tmp_path / 'other/skills')


@pytest.mark.parametrize('relative', ['productivity/xlsx', '.archive/xlsx', 'xlsx'])
def test_audited_xlsx_revision_is_discoverable_but_requires_explicit_trust(tmp_path, relative):
    root = tmp_path / 'skills'
    copy_xlsx_skill(root / relative, reviewed_noqa=True)
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    candidates = catalog.query('xlsx', capability='xlsx.inspect')['candidates']
    assert len(candidates) == 1
    row = candidates[0]
    assert row['skill_id'] == 'productivity/xlsx'
    assert row['adapter_status'] == 'untrusted' and row['executable'] is False
    binding = catalog.trust_adapter(row['skill_id'])
    assert binding['script_sha256'] == XLSX_REVIEWED_HELPER_SHA256
    assert catalog.lookup(row['skill_id'])['executable'] is True


@pytest.mark.parametrize('changed_file', ['SKILL.md', 'scripts/xlsx_read.py'])
def test_another_comment_is_not_covered_by_the_xlsx_revision(tmp_path, changed_file):
    root = tmp_path / 'skills'
    source = root / 'productivity/xlsx'
    copy_xlsx_skill(source, reviewed_noqa=True)
    path = source / changed_file
    path.write_bytes(path.read_bytes() + b'\n# Another annotation\n')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    assert catalog.query('xlsx', capability='xlsx.inspect')['candidates'] == []
    with pytest.raises(ValueError, match='no registered adapter'):
        catalog.trust_adapter('productivity/xlsx')


@pytest.mark.parametrize('kwargs', [{'limit': 0}, {'limit': 11}, {'q': 'x' * 4097}, {'include_cold': 1}])
def test_query_budgets(tmp_path, kwargs):
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    with pytest.raises(ValueError):
        catalog.query(**({'q': 'xlsx'} | kwargs))


def test_oversized_and_invalid_skill_are_retained_but_not_discovered(tmp_path):
    root = tmp_path / 'skills'
    path = skill(root, relative='a/large')
    path.write_bytes(b'x' * 65537)
    bad = skill(root, relative='a/bad')
    bad.write_text('not frontmatter')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    assert catalog.sync(root)['total'] == 2
    assert catalog.lookup('a/large')['status'] == 'unavailable'
    assert catalog.lookup('a/bad')['status'] == 'unavailable'
    assert catalog.query('large')['candidates'] == []


def test_declared_name_collision_with_other_directory_name_refuses_bare_alias(tmp_path):
    root = tmp_path / 'skills'
    skill(root, name='book', relative='a/one')
    skill(root, name='other', relative='b/book')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    assert catalog.lookup('a/one')['load_name'] == 'a/one'


def test_symlink_destination_cannot_escape_materialization(tmp_path):
    root = tmp_path / 'skills'
    skill(root, relative='a/book')
    catalog = catalog_type()(tmp_path / 'db.sqlite', tmp_path / 'owned')
    catalog.sync(root)
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    (tmp_path / 'linked').symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ValueError):
        catalog.materialize(tmp_path / 'linked/skills')
    assert list(elsewhere.iterdir()) == []
