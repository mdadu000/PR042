import pytest

pytest.skip("Legacy cloud guideline workflow removed in the guidelines-first redesign.", allow_module_level=True)

from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import pytest
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from PIL import Image, ImageDraw
from app.config import Settings
from app.guidelines import inspect_xlsx_guideline

def test_multisheet_unicode_rules_tables_formatting_and_embedded_visual(tmp_path):
    image_path=tmp_path/'sample.png'
    image=Image.new('RGB',(160,70),'white');ImageDraw.Draw(image).text((5,5),'Nom: \u00c9lodie Garc\u00eda',fill='black');image.save(image_path)
    workbook=Workbook();sheet=workbook.active;sheet.title='Consignes'
    sheet.append(['R\u00e8gle historique','Conserver l\u2019orthographe d\u2019origine','\u00c9lodie Garc\u00eda'])
    sheet.append(['Valeur absente','laisser vide']);sheet.append(['Date','Format JJ/MM/AAAA'])
    sheet.add_image(XLImage(str(image_path)),'A5')
    table=__import__('openpyxl').worksheet.table.Table(displayName='Rules',ref='A1:B3');sheet.add_table(table)
    second=workbook.create_sheet('Campos');second.append(['Campo','Regla']);second.append(['Lugar','Mantener los acentos'])
    target=tmp_path/'guideline.xlsx';workbook.save(target)
    result=inspect_xlsx_guideline(target,tmp_path/'out',Settings(_env_file=None))
    assert result.sheet_names==['Consignes','Campos']
    text='\n'.join(result.sections)
    assert '\u00c9lodie Garc\u00eda' in text and 'Mantener los acentos' in text
    assert result.visual_examples and 'Valeur absente' in result.visual_examples[0].context
    assert any('Rules' in note for note in result.formatting_notes)

def test_malformed_and_unsafe_expansion_are_rejected(tmp_path):
    malformed=tmp_path/'bad.xlsx';malformed.write_bytes(b'not a workbook')
    with pytest.raises(ValueError,match='valid XLSX'):
        inspect_xlsx_guideline(malformed,tmp_path/'out',Settings(_env_file=None))
    bomb=tmp_path/'bomb.xlsx'
    with ZipFile(bomb,'w',ZIP_DEFLATED) as archive:
        archive.writestr('xl/workbook.xml',b'<workbook/>');archive.writestr('xl/opaque.bin',b'A'*(2*1024*1024))
    with pytest.raises(ValueError,match='compression ratio'):
        inspect_xlsx_guideline(bomb,tmp_path/'bomb-out',Settings(_env_file=None))


def test_large_opaque_archive_member_stays_bounded_in_parser_memory(tmp_path):
    import tracemalloc
    from zipfile import ZipFile, ZIP_DEFLATED
    workbook=Workbook();workbook.active['A1']='Field';source=tmp_path/'large.xlsx';workbook.save(source)
    # This mimics sizeable non-text package payload without invoking any provider.
    with ZipFile(source,'a',ZIP_DEFLATED) as archive:
        archive.writestr('custom/opaque.bin',__import__('os').urandom(2*1024*1024))
    tracemalloc.start()
    result=inspect_xlsx_guideline(source,tmp_path/'out',Settings(_env_file=None))
    _,peak=tracemalloc.get_traced_memory();tracemalloc.stop()
    assert result.rows_read==1
    assert peak<32*1024*1024


def test_configured_limits_and_minimum_disk_reserve(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from app.batches import BatchService
    settings=Settings(_env_file=None)
    assert (settings.max_guideline_mb,settings.max_template_mb,settings.max_image_mb,settings.max_pdf_mb)==(500,100,100,250)
    assert (settings.max_batch_files,settings.max_batch_mb,settings.concurrent_uploads,settings.min_free_disk_gb)==(2000,20480,3,10)
    service=BatchService(settings,object())
    monkeypatch.setattr('app.batches.shutil.disk_usage',lambda path:SimpleNamespace(free=10*1024**3))
    assert service._disk_reserve_ok(tmp_path)
    assert not service._disk_reserve_ok(tmp_path,1)
    monkeypatch.setattr('app.batches.shutil.disk_usage',lambda path:SimpleNamespace(free=10*1024**3+1024))
    assert service._disk_reserve_ok(tmp_path,1024)


@pytest.mark.asyncio
async def test_path_guideline_cache_is_versioned_and_preserves_original(tmp_path):
    import json, aiosqlite
    from app.batches import BatchService
    from app.schemas import ExtractionSpec
    spec=ExtractionSpec.model_validate({'fields':[{'name':'Nom','required':True}]}).model_dump(mode='json')
    class MockProvider:
        calls=0
        async def interpret_guidelines(self,model,text,images=None):
            self.calls+=1
            return {'text':json.dumps(spec,ensure_ascii=False)}
    settings=Settings(_env_file=None,storage_dir=tmp_path/'storage',database_path=tmp_path/'db.sqlite3',min_free_disk_gb=1)
    settings.storage_dir.mkdir()
    async with aiosqlite.connect(settings.database_path) as db:
        await db.execute('CREATE TABLE guideline_cache (id TEXT PRIMARY KEY, checksum TEXT UNIQUE, spec_json TEXT NOT NULL, source_name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)');await db.commit()
    provider=MockProvider();service=BatchService(settings,provider)
    source=tmp_path/'guide.txt';source.write_text('Extract Nom; preserve accents: Jos\u00e9',encoding='utf-8')
    first=await service.interpret_guidelines_path(source,'guide.txt')
    second=await service.interpret_guidelines_path(source,'guide.txt')
    assert first[0]==second[0] and second[2] and provider.calls==1
    assert list((settings.storage_dir/'guidelines'/'originals').glob('*-guide.txt'))


def _make_workbook_with_images(tmp_path,image_count,repeats=1):
    workbook=Workbook();sheet=workbook.active;sheet.title='Examples';sheet.append(['Reference','Visual rules'])
    images_dir=tmp_path/'imgs';images_dir.mkdir(exist_ok=True)
    for i in range(image_count):
        image_path=images_dir/f'image-{i}.png'
        image=Image.new('RGB',(8,8),(i%255,(i*3)%255,(i*7)%255));image.save(image_path)
        for repeat in range(repeats):sheet.add_image(XLImage(str(image_path)),f'A{2+i*repeats+repeat}')
    target=tmp_path/f'images-{image_count}-{repeats}.xlsx';workbook.save(target);return target


def test_more_than_forty_unique_embedded_visuals_are_supported(tmp_path):
    target=_make_workbook_with_images(tmp_path,102)
    result=inspect_xlsx_guideline(target,tmp_path/'out',Settings(_env_file=None))
    assert len(result.visual_examples)==102
    assert result.unique_media_discovered==102
    assert result.visual_placements==102


def test_repeated_placements_share_one_decoded_media_file(tmp_path):
    target=_make_workbook_with_images(tmp_path,1,repeats=55)
    result=inspect_xlsx_guideline(target,tmp_path/'out',Settings(_env_file=None))
    assert result.unique_media_discovered==55
    assert len(result.visual_examples)==1
    assert result.visual_placements==55
    assert result.images_reused==54
    assert len(result.visual_examples[0].placements)==55


def test_project_specification_discovery_is_dynamic_and_filters_reference_noise():
    from app.batches import _discover_project_specs
    sections=['Worksheet: Overview; row 1: A1=Project DEMO_036',
              'Worksheet: Overview; row 2: A1=Project DEMO_042',
              'Worksheet: Rules; row 8: A1=DEMO_036 requirements',
              'Worksheet: Rules; row 9: A1=DEMO_042 requirements',
              'Worksheet: Images; row 4: A1=I4387439-00022']
    assert _discover_project_specs(sections,'guideline.xlsx')==['DEMO_036','DEMO_042']
    assert _discover_project_specs([], 'Client Specification XY7-040.xlsx')==['XY7-040']


def test_structured_exclusion_list_is_kept_local_and_zero_format_preserved(tmp_path):
    workbook=Workbook();ws=workbook.active;ws.title='DoNotKey'
    ws.append(['Filename prefix']);ws.append(['00123']);ws.append([42]);ws['A3'].number_format='00000'
    rules=workbook.create_sheet('Rules');rules.append(['Preserve source identifiers exactly'])
    source=tmp_path/'exclusions.xlsx';workbook.save(source)
    result=inspect_xlsx_guideline(source,tmp_path/'out',Settings(_env_file=None))
    assert result.exclusion_lists and result.exclusion_lists[0]['values']==['00123','00042']
    assert not any('00123' in section or '00042' in section for section in result.sections)
    assert any('structured filename-prefix exclusion list with 2 entries' in section for section in result.sections)


def test_named_exclusion_sheet_chooses_dense_prefix_column_and_redacts_ai_text(tmp_path):
    workbook=Workbook();ws=workbook.active;ws.title='DoNotKey (demo)'
    ws['A1']='Filename and exclusions';ws['C3']='Do not key prefixes';
    for index in range(120):ws.cell(index+5,2,f'000{index:03d}')
    source=tmp_path/'dense-list.xlsx';workbook.save(source)
    result=inspect_xlsx_guideline(source,tmp_path/'out',Settings(_env_file=None))
    assert result.exclusion_lists and len(result.exclusion_lists[0]['values'])==120
    assert result.exclusion_lists[0]['column']=='B'
    all_text='\n'.join(result.sections)
    assert 'stored locally as an exclusion-list value' in all_text
    assert '000000' not in all_text and '000119' not in all_text



@pytest.mark.asyncio
async def test_dynamic_wide_template_clears_examples_and_preserves_unicode_headers(tmp_path):
    import aiosqlite,json,io
    from app.batches import BatchService,SCHEMA_SQL
    from openpyxl import load_workbook
    from app.schemas import ExtractionSpec
    settings=Settings(_env_file=None,storage_dir=tmp_path/'storage',database_path=tmp_path/'wide.sqlite3',min_free_disk_gb=1)
    settings.storage_dir.mkdir();service=BatchService(settings,object())
    headers=['DocType','Doctype','ImageID','Name','Age','Date']+[f'Extra{i}' for i in range(86)]
    wb=Workbook();ws=wb.active;ws.title='Output';ws.append(headers)
    for n in range(5):ws.append(['SAMPLE','sample','0000','Example','90','1900-01-01']+[None]*86)
    template=settings.storage_dir/'wide.xlsx';wb.save(template)
    spec=ExtractionSpec.model_validate({'fields':[{'name':'DocType','output_column':'DocType'},{'name':'Doctype','output_column':'Doctype'},{'name':'ImageID','output_column':'ImageID'},{'name':'Name','output_column':'Name'},{'name':'Age','output_column':'Age'},{'name':'Date','output_column':'Date'}]}).model_dump(mode='json')
    spec['json_schema']=ExtractionSpec.model_validate(spec).json_schema()
    async with aiosqlite.connect(settings.database_path) as db:
        await db.executescript(SCHEMA_SQL)
        await db.execute('INSERT INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)',('wide-spec','h',json.dumps(spec),'guide.xlsx'))
        await db.execute('INSERT INTO batches(id,spec_id,template_path,status,total) VALUES(?,?,?,?,?)',('wide-batch','wide-spec',str(template),'complete',1))
        record={'DocType':'Birth','Doctype':'BIRTH','ImageID':'000042','Name':'Jos\u00e9 Garc\u00eda','Age':'about 90 years','Date':'14 ao\u00fbt 1890','_source_filename':'scan.png','_page':1,'_evidence':[]}
        await db.execute('INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,position,status) VALUES(?,?,?,?,?,?,?)',('wide-doc','wide-batch','scan.png','x','hash',1,'complete'))
        await db.execute('INSERT INTO records(batch_id,document_id,record_index,data_json,unresolved) VALUES(?,?,?,?,?)',('wide-batch','wide-doc',0,json.dumps(record,ensure_ascii=False),0));await db.commit()
    output=load_workbook(io.BytesIO(await service.export_workbook('wide-batch')),data_only=True)['Output']
    assert [output.cell(1,c).value for c in range(1,93)]==headers
    assert [output.cell(2,c).value for c in range(1,7)]==['Birth','BIRTH','000042','Jos\u00e9 Garc\u00eda','about 90 years','14 ao\u00fbt 1890']
    assert output['A3'].value is None
    assert load_workbook(template,data_only=True)['Output']['A2'].value=='SAMPLE'


@pytest.mark.asyncio
async def test_completed_guideline_sections_are_reused_after_quota_pause(tmp_path):
    import aiosqlite,json
    from app.batches import BatchService
    from app.provider import ProviderError
    from app.schemas import ExtractionSpec
    spec=ExtractionSpec.model_validate({'fields':[{'name':'Name'}]}).model_dump(mode='json')
    class MockProvider:
        calls=0
        async def interpret_guidelines(self,model,text,images=None):
            self.calls+=1
            if self.calls==2:raise ProviderError('synthetic quota pause',quota_exhausted=True,status_code=429)
            return {'text':json.dumps(spec)}
    settings=Settings(_env_file=None,storage_dir=tmp_path/'storage',database_path=tmp_path/'db.sqlite3',min_free_disk_gb=1)
    settings.storage_dir.mkdir()
    async with aiosqlite.connect(settings.database_path) as db:
        await db.execute('CREATE TABLE guideline_cache (id TEXT PRIMARY KEY, checksum TEXT UNIQUE, spec_json TEXT NOT NULL, source_name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)');await db.commit()
    source=tmp_path/'long.txt';source.write_text('Rule A.'+chr(10)+'x'*8500+chr(10)+'Rule B.',encoding='utf-8')
    provider=MockProvider();service=BatchService(settings,provider)
    with pytest.raises(ProviderError):await service.interpret_guidelines_path(source,'long.txt')
    completed=await service.interpret_guidelines_path(source,'long.txt')
    assert completed[1]['fields'][0]['name']=='Name'
    assert provider.calls==4
    async with aiosqlite.connect(settings.database_path) as db:
        async with db.execute('SELECT COUNT(*) FROM guideline_sections') as cur:assert (await cur.fetchone())[0]==3


@pytest.mark.asyncio
async def test_filename_prefix_exclusion_skips_inference(tmp_path):
    import aiosqlite,json
    from app.batches import BatchService,SCHEMA_SQL
    from app.schemas import ExtractionSpec
    fixture=Path(__file__).parent/'fixtures'/'synthetic_record.png'
    settings=Settings(_env_file=None,storage_dir=tmp_path/'storage',database_path=tmp_path/'db.sqlite3',min_free_disk_gb=1)
    settings.storage_dir.mkdir();batch_dir=settings.storage_dir/'batches'/'b';batch_dir.mkdir(parents=True)
    image_path=batch_dir/'excluded.png';image_path.write_bytes(fixture.read_bytes())
    spec=ExtractionSpec.model_validate({'fields':[{'name':'Name'}]}).model_dump(mode='json');spec['exclusion_lists']=[{'name':'DoNotKey','values':['excluded'],'match_mode':'filename_prefix','leading_zero_policy':'exact'}]
    class MockProvider:
        calls=0
        async def extract_spec(self,*args):self.calls+=1;raise AssertionError('excluded documents must not reach inference')
    async with aiosqlite.connect(settings.database_path) as db:
        await db.executescript(SCHEMA_SQL)
        await db.execute('INSERT INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)',('s','h',json.dumps(spec),'g.xlsx'))
        await db.execute("INSERT INTO batches(id,spec_id,status,total,external_authorized) VALUES('b','s','processing',1,1)")
        await db.execute("INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,position,status) VALUES('d','b','excluded.png',?,'h',1,'queued')",(str(image_path),));await db.commit()
    provider=MockProvider();service=BatchService(settings,provider);await service.process_document('d')
    async with aiosqlite.connect(settings.database_path) as db:
        async with db.execute("SELECT status FROM documents WHERE id='d'") as cur:assert (await cur.fetchone())[0]=='excluded'
    assert provider.calls==0
