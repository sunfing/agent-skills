"""Update the supplied workbook with linked forestry reports using native Excel."""
import argparse
from copy import deepcopy
from decimal import Decimal
import hashlib
from itertools import groupby
import json
import math
import os
from pathlib import Path
import posixpath
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from xml.dom import minidom
import zipfile

ROOT = Path(__file__).resolve().parents[1]
REPORT_NAMES = ['A.1'] + [f'B.{i}' for i in range(1, 8)] + ['C.1']
INPUT_NAMES = ['原始因子表', '外业调查表', '内业处理表']
REPLACED_NAMES = set(REPORT_NAMES) | {'现状调查表', '小班明细'} | {str(i) for i in range(1, 8)}
NS = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
TYPES = ['防护林林地', '特用林林地', '用材林林地', '经济林林地', '薪炭林林地', '苗圃地', '其他林地']
CLASSES = ['乔木林地', '竹林地', '国家特别规定灌木林地', '一般灌木林地', '疏林地', '未成林造林地', '苗圃地', '采伐迹地', '火烧迹地', '宜林地', '其他林地']
FORESTS = ['国家级一级公益林', '国家级二级公益林', '国家级三级公益林', '省级公益林', '市县级公益林', '重点商品林', '一般商品林']
ECO = ['自然保护区', '森林公园', '湿地公园', '风景名胜区']
OWNERS = ['合计', '国有', '集体']
AREA_FORMAT = '0.0000;-0.0000;;@'
VOLUME_FORMAT = '0.0;-0.0;;@'
COUNT_FORMAT = '0;-0;;@'
C1_FIELDS = {'M3','D4','M4','R4','A15','A20','A22','A24','A26','A28','A30','A34'}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def col(n):
    s = ''
    while n:
        n, rem = divmod(n - 1, 26)
        s = chr(65 + rem) + s
    return s


def normal(s):
    # Only visual whitespace is ignored.  Field spelling, punctuation and units
    # remain strict so an old or renamed column cannot be silently reused.
    return re.sub(r'\s+', '', str(s or ''))


def read_book(path):
    """Read cached cells and XML, without modifying the native workbook."""
    with zipfile.ZipFile(path) as z:
        wb = ET.fromstring(z.read('xl/workbook.xml'))
        rels = {r.attrib['Id']: r.attrib['Target'] for r in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))}
        shared = []
        if 'xl/sharedStrings.xml' in z.namelist():
            shared = [''.join(t.text or '' for t in si.findall('.//s:t', NS)) for si in ET.fromstring(z.read('xl/sharedStrings.xml'))]
        result = {}
        styles = ET.fromstring(z.read('xl/styles.xml'))
        for sheet_index, sh in enumerate(wb.find('s:sheets', NS)):
            key = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
            part = rels[sh.attrib[key]]
            part = part.lstrip('/') if part.startswith('/') else posixpath.normpath('xl/' + part)
            xml = ET.fromstring(z.read(part))
            cells = {}
            for c in xml.findall('.//s:sheetData/s:row/s:c', NS):
                t = c.attrib.get('t'); v = c.find('s:v', NS); f = c.find('s:f', NS)
                value = v.text if v is not None else None
                if t == 's': value = shared[int(value)]
                elif t == 'inlineStr': value = ''.join(e.text or '' for e in c.findall('.//s:t', NS))
                elif t not in ('str', 'e') and value is not None:
                    value = float(value)
                    if value.is_integer(): value = int(value)
                cells[c.attrib['r']] = {'value': value, 'formula': f.text if f is not None else None, 'shared_formula': f is not None and f.attrib.get('t') == 'shared', 'type': t, 'style': int(c.attrib.get('s', 0))}
            names = {n.attrib['name']: n.text for n in wb.findall('s:definedNames/s:definedName', NS)
                     if n.attrib.get('localSheetId') == str(sheet_index)}
            result[sh.attrib['name']] = {'cells': cells, 'xml': xml, 'styles': styles, 'part': part,
                                        'names': names, 'state': sh.attrib.get('state', 'visible')}
        if any(n.startswith('xl/externalLinks/externalLink') and n.endswith('.xml') for n in z.namelist()):
            raise ValueError('External workbook links are not supported')
        return result


def val(sheet, address):
    return sheet['cells'].get(address, {}).get('value')


def number(v, label, positive=False):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 or (positive and v == 0):
        raise ValueError(f'Invalid or missing {label}: {v}')
    return v


def text(v):
    return str(v).strip() if v is not None else ''


# Canonical internal-input schema copied from the current supplied template.
# Header spelling is strict; only line breaks and ordinary whitespace are ignored.
INPUT_HEADERS = ['市','县','乡','村','林班号(村小组)','小班号林地落界','使用林地序号','面积hm2',
 '原始地类','现状地类','林地类型','林地权属','森林类别','公益林事权','林地保护等级','林种',
 '起源','重点生态区域','优势树种','龄组(产期)','林龄','平均树高m','平均胸径cm','郁闭度(覆盖度)',
 '每公顷蓄积m3','小班蓄积m3','株数','坡向','坡位','坡度','土壤类型','土层厚度cm',
 '建设内容','工程类别','使用林地性质','备注']
HEBEI_BASIS = '财税〔2015〕122号、冀财税〔2016〕25号'
HEBEI_NOTE = ('河北省参考标准：郁闭度0.2以上乔木林地（含采伐迹地、火烧迹地）、竹林地、苗圃地10元/平方米；'
 '灌木林地、疏林地、未成林造林地6元/平方米。国家级、省级公益林加倍；城市规划区内再加倍；'
 '规划区外经营性项目加倍。B.7 的现行两档表式对宜林地等其他情况显示待核定。')
TEMP_FEE_NOTE = ('注：本项目属于临时使用林地，依据财税〔2023〕9 号、国家林业和草原局 2023 年第 13 号公告，'
 '不征收森林植被恢复费；用地单位须按《森林法》第三十八条落实植被与林业生产条件恢复，自行承担恢复工程费用。')
PERM_FEE_HEADER = (
 '收费标准：《关于调整森林植被恢复费征收标准的通知》（冀财税〔2016〕25号）\n'
 '（一）郁闭度0.2以上的乔木林地（含采伐迹地、火烧迹地）、竹林地、苗圃地，每平方米10元；灌木林地、疏林地、未成林造林地，每平方米6元；宜林地，每平方米3元。\n'
 '（二）国家和省级公益林地，按照（一）款规定征收标准2倍征收。\n'
 '（三）城市规划区的林地，按照（一）、（二）款规定征收标准2倍征收。\n'
 '（四）城市规划区外的林地，按占用征收林地建设项目性质实行不同征收标准。属于公共基础设施、公共事业和国防建设项目的，按照（一）、（二）款规定征收标准征收；属于经营性建设项目的，按照（一）、（二）款规定征收标准2倍征收。'
)


def input_columns(sheet):
    row = []
    for address, cell in sheet['cells'].items():
        letters=address.rstrip('0123456789')
        if address[len(letters):] != '3' or cell.get('value') in (None, ''):
            continue
        index=0
        for char in letters:index=index*26+ord(char)-64
        row.append((index,letters,str(cell['value'])))
    row.sort(key=lambda item:item[0])
    actual = [normal(value) for _, _, value in row]
    expected_headers = [normal(value) for value in INPUT_HEADERS]
    if actual != expected_headers:
        missing = [h for h in INPUT_HEADERS if normal(h) not in actual]
        extra = [v for v in actual if v not in expected_headers]
        mismatch = next((i for i, pair in enumerate(zip(actual, expected_headers), 1) if pair[0] != pair[1]), None)
        raise ValueError(
            f'内业处理表 headers do not match the current template; '
            f'first_mismatch_column={mismatch}, missing={missing}, extra={extra}'
        )
    return [letters for _, letters, _ in row]


def forest_display(category, authority):
    if category in ('重点公益林','一般公益林'):
        return category[:2] + {'国家公益林':'国家','地方公益林':'地方'}.get(authority,'?') + '公益林'
    return category


def prepare(book, cfg):
    if '内业处理表' not in book:
        raise ValueError('内业处理表 is required; legacy 33-column A.1 cannot be used as the new input')
    if not text(cfg.get('project_name')) or cfg.get('use_nature') not in ('临时','永久'):
        raise ValueError('Confirm project_name and use_nature')
    cfg['forest_map'] = {'重点商品林':'重点商品林','一般商品林':'一般商品林',**cfg.get('forest_map',{})}
    if any(v not in FORESTS for v in cfg['forest_map'].values()):raise ValueError('Invalid forest_map target')
    cfg['_columns'] = input_columns(book['内业处理表'])
    cfg.setdefault('land_type_map', {})
    cfg.setdefault('land_class_map', {})
    cfg.setdefault('state_units', {})
    if cfg['land_type_map'] not in ({}, {'能源林林地':'薪炭林林地'}):
        raise ValueError('Confirm the land_type_map from 能源林林地 to 薪炭林林地')
    if cfg['land_class_map'] not in ({}, {'其他无立木林地':'其他林地'}):
        raise ValueError('Confirm the land_class_map from 其他无立木林地 to 其他林地')
    if not isinstance(cfg['state_units'], dict):
        raise ValueError('state_units must map state-owned parcel IDs to confirmed operating units')
    rows = sorted({int(''.join(filter(str.isdigit,a))) for a,c in book['内业处理表']['cells'].items()
                   if c['value'] not in (None,'') and int(''.join(filter(str.isdigit,a)))>=4})
    records=[];seen=set()
    for rr in rows:
        v=[val(book['内业处理表'],f'{c}{rr}') for c in cfg['_columns']]
        if all(x in (None,'') for x in v):continue
        ident=text(v[6])
        if not ident or ident in seen:raise ValueError(f'Missing/duplicate parcel ID: {ident}')
        seen.add(ident)
        lc,lt=text(v[9]),text(v[10]);fc=forest_display(text(v[12]),text(v[13]))
        level={'1':'Ⅰ','2':'Ⅱ','3':'Ⅲ','4':'Ⅳ','I':'Ⅰ','II':'Ⅱ','III':'Ⅲ','IV':'Ⅳ'}.get(text(v[14]),text(v[14]))
        if (cfg['land_class_map'].get(lc,lc) not in CLASSES or cfg['land_type_map'].get(lt,lt) not in TYPES
                or fc not in cfg['forest_map'] or level not in ['Ⅰ','Ⅱ','Ⅲ','Ⅳ']):
            raise ValueError(f'Unresolved classification: parcel {ident}: {lc}/{lt}/{fc}/{level}')
        if any(not text(x) for x in v[:4]) or v[11] not in ('国有','集体'):
            raise ValueError(f'Incomplete administration or unsupported ownership for the status-form template: {ident}')
        if text(v[34]) not in ('',cfg['use_nature']):raise ValueError(f'Use nature conflict: {ident}')
        area=number(v[7],f'occupied area {ident}',True)
        vol=number(v[25],f'approved tree stock {ident}') if lc=='乔木林地' else 0
        for idx in (21,22,23,24,25,26,29,31):
            if v[idx] not in (None,''):
                number(v[idx],f'{INPUT_HEADERS[idx]} {ident}')
        if v[23] not in (None,'') and v[23]>1:
            raise ValueError(f'Canopy must be within 0..1, not a percentage: {ident}')
        if v[26] not in (None,'') and int(v[26])!=v[26]:
            raise ValueError(f'Tree count must be an integer: {ident}')
        unit = cfg['state_units'].get(ident)
        if v[11] == '国有' and (not isinstance(unit,str) or not text(unit)):
            raise ValueError(f'Confirm the state-owned operating unit in state_units: parcel {ident}')
        records.append(dict(id=ident,source=rr,values=v,admin=tuple(map(text,v[:4])),own=v[11],land_class=lc,
                            state_unit=text(unit),
                            land_type=lt,forest_category=fc,level=level,area=area,volume=vol))
    if not records:raise ValueError('No input records')
    if set(cfg['state_units']) - {r['id'] for r in records if r['own']=='国有'}:
        raise ValueError('state_units refers to an unknown or non-state-owned parcel')
    eco=cfg.get('ecology',{})
    if eco.get('mode')=='none':
        if eco.get('confirmed') is not True or any(text(r['values'][17]) not in ('','其他区域','不涉及','无') for r in records):
            raise ValueError('Confirm ecological non-involvement; A.1 must not hide an involved region')
    elif eco.get('mode')=='records':
        covered=set();keys=set()
        areas={r['id']:r['area'] for r in records}
        for row in eco.get('records',[]):
            ids=row.get('parcel_ids',[]);key=(row.get('kind'),row.get('name'))
            if row.get('kind') not in ECO or not text(row.get('name')) or not text(row.get('level')) or key in keys:
                raise ValueError('Invalid ecological record')
            if not ids or len(set(ids))!=len(ids) or set(ids)-seen:raise ValueError('Invalid ecological parcel IDs')
            overlaps=row.get('parcel_areas',{})
            if not isinstance(overlaps,dict) or set(overlaps)-set(ids):
                raise ValueError('Ecological parcel_areas must refer to the listed parcel IDs')
            for ident,area in overlaps.items():
                if number(area,f'ecological overlap {ident}',True)>areas[ident]:
                    raise ValueError(f'Ecological overlap exceeds parcel area: {ident}')
            covered.update(ids);keys.add(key)
        if not keys:raise ValueError('Empty ecological records')
        if any(r['id'] not in covered and text(r['values'][17]) not in ('','其他区域','不涉及','无') for r in records):
            raise ValueError('Unmapped ecological involvement')
        if any(r['id'] in covered and text(r['values'][17]) in ('','其他区域','不涉及','无') for r in records):
            raise ValueError('Ecological configuration conflicts with 内业处理表: confirm involvement there first')
    else:raise ValueError('ecology mode must be confirmed')
    fee=cfg.get('fee',{})
    if fee.get('mode') not in ('reference','charge'):
        raise ValueError('Fee measurement is required for both permanent and temporary use; fee.mode must be reference or charge')
    if cfg['use_nature']=='临时' and fee['mode']=='charge':raise ValueError('Temporary use is reference only')
    if fee.get('region')!='河北省':raise ValueError('Fee template region mismatch: provide the new regional standard before use')
    if not isinstance(fee.get('urban_planning_area'),bool) or fee.get('project_kind') not in ('公共基础设施','公共事业','国防','经营性'):
        raise ValueError('Confirm urban_planning_area and project_kind')
    for r in records:
        if r['land_class']=='乔木林地':number(r['values'][23],f'canopy {r["id"]}')
    cfg.setdefault('status_fields',{})
    cfg['_identifier_formats']={}
    for r in records:
        for idx in (4,5,6):
            address=f'{cfg["_columns"][idx]}{r["source"]}'
            fmt=number_format(book['内业处理表'],book['内业处理表']['cells'].get(address,{}).get('style',0))
            # Explicit zero padding is meaningful in identifiers. Never infer a width.
            cfg['_identifier_formats'][address]=fmt if re.fullmatch('0+',fmt) else '0'
    if set(cfg['status_fields'])-C1_FIELDS:raise ValueError('Unsupported status_fields address')
    existing = book.get('C.1', book.get('现状调查表'))
    if existing is not None:
        for address in C1_FIELDS - {'A15'}:
            cell=existing['cells'].get(address,{})
            if cell.get('value') is not None and not cell.get('formula') and not cell.get('shared_formula'):
                cfg['status_fields'].setdefault(address,cell['value'])
    return records


def groups(records):
    result=[()]
    def walk(prefix):
        if len(prefix)==4:return
        for child in dict.fromkeys(r['admin'][:len(prefix)+1] for r in records if r['admin'][:len(prefix)]==prefix):
            result.append(child);walk(child)
    walk(())
    return result


def make_sheet(name, head, cols):
    return dict(name=name,head=head,cols=cols,cells={},merges=[],formats=[],heights={},checks={},alignments=[])


def merge(s, address, value):
    s['merges'].append(address);s['cells'][address.split(':')[0]]=value


def expected(records, metric):
    return float(sum((Decimal(str(r[metric])) for r in records),Decimal(0)))


def literal(value):
    return '"'+str(value).replace('"','""')+'"'


def link(column,row):
    ref=f"'内业处理表'!{column}{row}"
    return f'IF({ref}="","",{ref})'


class Totals:
    """Select live classifications over A.1 detail linked to 内业处理表."""
    keys = dict(zip('ABCD', range(4)))
    fields = {'K':'own','I':'land_class','J':'land_type','L':'forest_category','M':'level','G':'id'}

    def __init__(self, records):
        self.records = records

    def formula(self, metric='area', criteria=(), members=None):
        records = self.records if members is None else members
        if not records:
            return '0'
        first, last = records[0]['detail'], records[-1]['detail']
        if last - first + 1 != len(records):
            raise ValueError('Report group must occupy consecutive detail rows')
        metric_col = 'H' if metric=='area' else 'W'
        def rng(column):
            return f"'A.1'!${column}${first}:${column}${last}"
        args = [rng(metric_col)]
        for column, value in criteria:
            condition = value if column=='U' else '=' + re.sub(r'([~*?])', r'~\1', value)
            args.extend([rng(column), literal(condition)])
        if not criteria:
            return f'SUM({rng(metric_col)})'
        return 'SUMIFS('+','.join(args)+')'

    def matches(self, record, criteria):
        for column, value in criteria:
            actual = record['admin'][self.keys[column]] if column in self.keys else record[self.fields[column]]
            if actual != value:
                return False
        return True

    def put(self, sheet, address, metric='area', criteria=(), members=None):
        sheet['cells'][address] = '=' + self.formula(metric, criteria, members)
        records = self.records if members is None else members
        sheet['checks'][address] = expected([r for r in records if self.matches(r,criteria)], metric)

    def union(self, sheet, address, metric, base, column, values, members=None):
        criteria = [base+[(column,value)] for value in values]
        sheet['cells'][address] = '=' + ('+'.join(self.formula(metric,test,members) for test in criteria) or '0')
        records = self.records if members is None else members
        sheet['checks'][address] = expected([r for r in records if any(self.matches(r,test) for test in criteria)],metric)


def report_groups(records):
    """Appendix B counts state units and collective villages within each county."""
    yield '合计', records
    counties = list(dict.fromkeys(r['admin'][:2] for r in records))
    for county in counties:
        members = [r for r in records if r['admin'][:2]==county]
        name = ''.join(county) if sum(key[1]==county[1] for key in counties)>1 else county[1]
        yield name+'小计', members
        units = list(dict.fromkeys(r['state_unit'] for r in members if r['own']=='国有'))
        for unit in units:
            yield unit+'小计', [r for r in members if r['own']=='国有' and r['state_unit']==unit]
        collective = [r for r in members if r['own']=='集体']
        for town in dict.fromkeys(r['admin'][2] for r in collective):
            town_records = [r for r in collective if r['admin'][2]==town]
            yield town+'小计', town_records
            for village in dict.fromkeys(r['admin'][3] for r in town_records):
                yield village, [r for r in town_records if r['admin'][3]==village]


def labels(s,gs,owners,start,shift):
    size=len(owners)
    for i,g in enumerate(gs):
        rr=start+i*size;label=['总计','合计','小计','计',g[-1] if g else ''][len(g)]
        merge(s,f'{col(shift+min(len(g),3))}{rr}:{col(shift+3)}{rr+size-1}',label)
        for j,o in enumerate(owners):s['cells'][f'{col(shift+4)}{rr+j}']=o
        if g and len(g)<4:
            end=i
            while end+1<len(gs) and gs[end+1][:len(g)]==g:end+=1
            merge(s,f'{col(shift+len(g)-1)}{rr}:{col(shift+len(g)-1)}{start+(end+1)*size-1}',g[-1])


def base_criteria(g,owner='计'):
    return list(zip('ABCD',g))+([('K',owner)] if owner!='计' else [])


REPORT_TITLES = {
    'C.1': '建设项目使用林地现状调查表',
    '现状调查表（续）': '建设项目使用林地现状调查表（续）',
    'A.1': '表A.1 使用林地小班因子调查表',
    'B.1': '表B.1 项目使用林地按使用林地类型面积蓄积统计表',
    'B.2': '表B.2 项目使用林地按地类面积统计表',
    'B.3': '表B.3 项目使用林地按森林类别面积统计表',
    'B.4': '表B.4 项目使用林地按林地保护等级面积统计表',
    'B.5': '表B.5 项目使用林地分森林类别按地类面积统计表',
    'B.6': '表B.6 项目使用重点生态区域林地面积统计表',
    'B.7': '表B.7 项目使用林地森林植被恢复费测算表',
}


def report_title(cfg, label, table=None):
    """Keep report headings from the template; project data belongs in report cells."""
    if table in REPORT_TITLES:
        return REPORT_TITLES[table]
    if label in REPORT_TITLES:
        return REPORT_TITLES[label]
    return label


def report_codes(mapping, target):
    return [target] + [code for code, mapped in mapping.items() if code != target and mapped == target]


def build(records,cfg):
    columns=cfg['_columns']
    # County and operating-unit ranges are contiguous. A.1 lists each parcel once.
    ordered = sorted(records,key=lambda r: (
        r['admin'][:2], r['own']!='国有', r['state_unit'], r['admin'][2:]))
    detail=make_sheet('A.1',4,29)
    detail['last']=4+len(ordered)
    detail['cells']['A1']=report_title(cfg,'A.1')
    detail['cells']['A4']='合计'
    detail['display_checks']={}
    indices=[0,1,2,3,4,5,6,7,9,10,11,12,14,15,16,17,18,19,21,22,23,24,25,26,32,33,34,None,35]
    for row,r in enumerate(ordered,5):
        r['detail']=row
        source=r['source']
        for dc,idx in enumerate(indices,1):
            expr='""' if idx is None else link(columns[idx],source)
            if dc==8:
                ref=f"'内业处理表'!{columns[7]}{source}"
                expr=f'IF(AND(ISNUMBER({ref}),{ref}>0),{ref},NA())'
            if dc==12:
                cat=f"'内业处理表'!{columns[12]}{source}"
                authority=f"'内业处理表'!{columns[13]}{source}"
                expr=f'IF({cat}="","",IF(OR({cat}="重点公益林",{cat}="一般公益林"),IF(OR({authority}="国家公益林",{authority}="地方公益林"),LEFT({cat},2)&LEFT({authority},2)&"公益林","待核定公益林事权"),{cat}))'
            if dc==13:
                ref=f"'内业处理表'!{columns[14]}{source}"
                for key,value in [('1','Ⅰ'),('2','Ⅱ'),('3','Ⅲ'),('4','Ⅳ'),('I','Ⅰ'),('II','Ⅱ'),('III','Ⅲ'),('IV','Ⅳ')]:
                    expr=f'IF({ref}&""={literal(key)},{literal(value)},{expr})'
            if dc==16:
                ref=f"'内业处理表'!{columns[17]}{source}"
                expr=f'IF(OR({ref}="",{ref}="其他区域",{ref}="不涉及",{ref}="无"),"",{ref})'
            if dc==23:
                ref=f"'内业处理表'!{columns[25]}{source}"
                expr=f'IF(I{row}<>"乔木林地","",IF(AND(ISNUMBER({ref}),{ref}>=0),{ref},NA()))'
            if dc==28:
                expr=literal('是' if cfg['fee']['urban_planning_area'] else '否')
            detail['cells'][f'{col(dc)}{row}']='='+expr
        for idx,dc in [(4,'E'),(5,'F'),(6,'G')]:
            fmt=cfg['_identifier_formats'].get(f'{columns[idx]}{source}','0')
            addr=f'{dc}{row}'
            detail['formats'].append((addr,fmt))
            value=r['values'][idx]
            if isinstance(value,(int,float)) and value>=0 and int(value)==value:
                detail['display_checks'][addr]=str(int(value)).zfill(len(fmt))
            elif isinstance(value,str):
                detail['display_checks'][addr]=value
        value=r['values'][26]
        detail['display_checks'][f'X{row}']='' if value in (None,'',0) else str(int(value))
    last=detail['last']
    for column,total in [('H',expected(records,'area')),('W',expected(records,'volume')),
                         ('X',sum(r['values'][26] or 0 for r in records))]:
        detail['cells'][f'{column}4']=f'=SUM({column}5:{column}{last})'
        detail['checks'][f'{column}4']=total
    detail['formats'] += [(f'H4:H{last}',AREA_FORMAT),(f'S5:U{last}',VOLUME_FORMAT),
                          (f'V5:W{last}',VOLUME_FORMAT),(f'W4:W4',VOLUME_FORMAT),
                          (f'X5:X{last}',COUNT_FORMAT),('X4:X4','0')]
    totals=Totals(ordered)
    sheets=[detail]
    groups_b=list(report_groups(ordered))
    forest_buckets=[FORESTS,FORESTS[:5],FORESTS[:3],FORESTS[:1],FORESTS[1:2],
                    FORESTS[2:3],FORESTS[3:4],FORESTS[4:5],FORESTS[5:],FORESTS[5:6],FORESTS[6:]]
    for n,(head,nc) in enumerate([(6,18),(5,14),(7,13),(5,7)],1):
        s=make_sheet(f'B.{n}',head,nc)
        s['cells']['A1']=report_title(cfg,s['name'])
        for i,(label,members) in enumerate(groups_b):
            start=head+1+i*3
            merge(s,f'A{start}:A{start+2}',label)
            for j,owner in enumerate(OWNERS):
                row=start+j
                s['cells'][f'B{row}']='小计' if i and j==0 else owner
                base=[] if j==0 else [('K',owner)]
                if n==1:
                    for index,lt in enumerate([None]+TYPES):
                        for offset,metric in enumerate(['area','volume']):
                            addr=f'{col(3+2*index+offset)}{row}'
                            if lt is None:
                                totals.put(s,addr,metric,base,members)
                            else:
                                totals.union(s,addr,metric,base,'J',report_codes(cfg['land_type_map'],lt),members)
                elif n==3:
                    for c,leaves in enumerate(forest_buckets,3):
                        totals.union(s,f'{col(c)}{row}','area',base,'L',
                                     [key for key,value in cfg['forest_map'].items() if value in leaves],members)
                else:
                    totals.put(s,f'C{row}','area',base,members)
                    for c,value in enumerate(CLASSES if n==2 else ['Ⅰ','Ⅱ','Ⅲ','Ⅳ'],4):
                        if n==2:
                            totals.union(s,f'{col(c)}{row}','area',base,'I',
                                         report_codes(cfg['land_class_map'],value),members)
                        else:
                            totals.put(s,f'{col(c)}{row}','area',base+[('M',value)],members)
        s['last']=head+3*len(groups_b)
        s['formats']=[(f'C{head+1}:{col(nc)}{s["last"]}',AREA_FORMAT)]
        if n==1:
            s['formats'] += [(f'{col(c)}{head+1}:{col(c)}{s["last"]}',VOLUME_FORMAT) for c in range(4,nc+1,2)]
            s['table_last']=s['last']
            s['last']+=1
            row=s['last']
            merge(s,f'A{row}:R{row}','注：建设项目变更使用林地的，应按表B.1—表B.6分别新增、减少使用林地生成统计表。')
            s['alignments'].append([f'A{row}:R{row}','left','center'])
            s['heights'][str(row)]=22
        sheets.append(s)
    s=make_sheet('B.5',5,13)
    s['cells']['A1']=report_title(cfg,'B.5')
    counties=list(dict.fromkeys(r['admin'][:2] for r in ordered))
    leaves=[FORESTS[:5],FORESTS[:3],FORESTS[3:4],FORESTS[4:5],FORESTS[5:],FORESTS[5:6],FORESTS[6:]]
    land_groups=[[code for lc in bucket for code in report_codes(cfg['land_class_map'],lc)]
                 for bucket in ([lc] for lc in CLASSES[:3])]
    land_groups.append([code for lc in CLASSES[3:] for code in report_codes(cfg['land_class_map'],lc)])
    for i,g in enumerate([()]+counties):
        start=6+7*i
        name='合计' if not g else ''.join(g) if sum(c[1]==g[1] for c in counties)>1 else g[1]
        merge(s,f'A{start}:A{start+6}',name)
        merge(s,f'B{start}:B{start+3}','公益林地')
        merge(s,f'B{start+4}:B{start+6}','商品林地')
        for j,label in enumerate(['小计','国家级公益林地','省级公益林地','其他公益林地','小计','重点商品林地','一般商品林地']):
            row=start+j
            s['cells'][f'C{row}']=label
            forest_codes=[key for key,value in cfg['forest_map'].items() if value in leaves[j]]
            for h,o in enumerate(OWNERS[1:]):
                base=base_criteria(g,o)
                totals.union(s,f'{col(4+h)}{row}','area',base,'L',forest_codes)
                for k,land_codes in enumerate(land_groups,1):
                    addr=f'{col(4+k*2+h)}{row}'
                    if k==len(land_groups):
                        # Land classes partition the total. Use the remainder for the Appendix B.5 other-land group.
                        s['cells'][addr]='='+f'{col(4+h)}{row}'+'-SUM('+','.join(f'{col(4+x*2+h)}{row}' for x in (1,2,3))+')'
                        matched=[r for r in ordered if totals.matches(r,base) and r['land_class'] in land_codes
                                 and r['forest_category'] in forest_codes]
                        s['checks'][addr]=expected(matched,'area')
                    else:
                        tests=[base+[('I',lc),('L',fc)] for lc in land_codes for fc in forest_codes]
                        s['cells'][addr]='='+('+'.join(totals.formula('area',test) for test in tests) or '0')
                        matched=[r for r in ordered if any(totals.matches(r,test) for test in tests)]
                        s['checks'][addr]=expected(matched,'area')
    s['last']=5+7*(1+len(counties))
    s['formats']=[(f'D6:M{s["last"]}',AREA_FORMAT)]
    sheets.append(s)
    s=make_sheet('B.6',5,10);s['cells']['A1']=report_title(cfg,'重点生态区域林地面积统计表','B.6')
    if cfg['ecology']['mode']=='none':
        source_range=f"'内业处理表'!{columns[17]}4:{columns[17]}{max(r['source'] for r in records)}"
        s['cells']['A6']=f'=IF(COUNTIFS({source_range},"<>",{source_range},"<>其他区域",{source_range},"<>不涉及",{source_range},"<>无")=0,"不涉及","需核查生态区域")';s['last']=6
    else:
        for row,reg in enumerate(cfg['ecology']['records'],6):
            selected=set(reg['parcel_ids'])
            members=[r for r in ordered if r['id'] in selected]
            overlaps=reg.get('parcel_areas',{})
            whole_rows=[r['detail'] for r in members if r['id'] not in overlaps]
            terms=[]
            for _,run in groupby(enumerate(whole_rows),key=lambda pair:pair[1]-pair[0]):
                run=list(run)
                first,last=run[0][1],run[-1][1]
                terms.append(f"'A.1'!H{first}:H{last}")
            for r in members:
                if r['id'] in overlaps:
                    area=overlaps[r['id']]
                    terms.append(f"IF('A.1'!H{r['detail']}>={area},{area},NA())")
            s['cells'][f'A{row}']=reg['name']
            s['cells'][f'B{row}']='=SUM('+','.join(terms)+')'
            s['checks'][f'B{row}']=float(sum(Decimal(str(overlaps.get(r['id'],r['area']))) for r in members))
            level_col=3+2*ECO.index(reg['kind'])
            s['cells'][f'{col(level_col)}{row}']=reg['level']
            s['cells'][f'{col(level_col+1)}{row}']=f'=B{row}'
            s['checks'][f'{col(level_col+1)}{row}']=s['checks'][f'B{row}']
        s['last']=5+len(cfg['ecology']['records'])
    s['formats']=[(f'B6:J{s["last"]}','0.0000;-0.0000;;@')]
    s['formats'] += [(f'{c}6:{c}{s["last"]}','@') for c in ('C','E','G','I')]
    sheets.append(s)
    sheets.append(build_fee(ordered,cfg,groups_b,totals))
    status=make_sheet('C.1',38,21)
    status['last']=38
    status['preserve_body']=True
    status['cells'].update(cfg['status_fields'])
    status['cells'].update({'A1':report_title(cfg,'C.1'),'D3':cfg['project_name'],
                            'A21':report_title(cfg,'现状调查表（续）')})
    # Keep the existing continuation and leave its manual responses blank.
    status['cells'].update({
        'A25':'','A27':'','A29':'','A31':'','A33':'','A35':'',
        'A37':'编制单位意见（单位印章）：',
    })
    status['alignments']=[[f'A{row}:S{row}','left','center'] for row in (25,27,29,31,33,35,37)]
    status_types=[TYPES[index] for index in (0,2,1,3,4,5,6)]
    status_classes=[[lc] for lc in CLASSES[:7]]+[CLASSES[7:9]]+[[lc] for lc in CLASSES[9:]]
    for metric,start in [('area',8),('volume',11)]:
        for j,owner in enumerate(OWNERS):
            row=start+j
            base=[] if j==0 else [('K',owner)]
            totals.put(status,f'D{row}',metric,base)
            for c,lt in enumerate(status_types,5):
                totals.union(status,f'{col(c)}{row}',metric,base,'J',report_codes(cfg['land_type_map'],lt))
            for c,bucket in enumerate(status_classes,12):
                codes=[code for lc in bucket for code in report_codes(cfg['land_class_map'],lc)]
                totals.union(status,f'{col(c)}{row}',metric,base,'I',codes)
        status['formats'].append((f'D{start}:U{start+2}',AREA_FORMAT if metric=='area' else VOLUME_FORMAT))
    if cfg['use_nature']=='临时':
        status['cells'].setdefault('A15','1、测算标准：'+TEMP_FEE_NOTE.removeprefix('注：'))
        status['cells']['A19']=(
            '=IF(ISNUMBER(\'B.7\'!D6),"2、测算结果："&TEXT(\'B.7\'!D6,"0")&"万元（临时使用林地不征收森林植被恢复费）","2、测算结果：待核定")')
    else:
        status['cells'].setdefault('A15','1、测算标准：'+HEBEI_BASIS+'。'+HEBEI_NOTE)
        fee_label='参考测算' if cfg['fee']['mode']=='reference' else '测算'
        status['cells']['A19']=(
            '=IF(ISNUMBER(\'B.7\'!D6),"2、测算结果：'+fee_label+' "&TEXT(\'B.7\'!D6,"0.0000")&"万元","2、测算结果：待核定")')
    sheets.append(status)
    for s in sheets:
        s.setdefault('table_last',s['last'])
        for v in s['cells'].values():
            if isinstance(v,str) and v.startswith('=') and len(v)>8000:raise ValueError('Formula too long; reduce workbook scope')
    return sheets


def build_fee(records,cfg,groups_b,totals):
    fee=cfg['fee'];s=make_sheet('B.7',5,10)
    is_temp=cfg['use_nature']=='临时'
    # The template reserves the merged A2:J2 row for the unit note.
    # Rows 3-5 match the standard appendix B single-column hierarchy layout.
    s['cells']['A2']='单位：面积—公顷；基础单价—元/平方米；金额—万元'
    s['cells']['A1']=report_title(cfg,'B.7')
    if fee['mode']=='not_applicable':
        raise ValueError('fee.mode must be reference or charge; both project natures require vegetation restoration measurement')
    s['cells'].update({'E3':'乔木林地等（10元类）','H3':'灌木林地等（6元类）'})
    if not is_temp:
        s['cells'].update({'F6':10,'I6':6})
    # Global project conditions are explicit; forest status remains a live predicate.
    factor=2 if fee['urban_planning_area'] or fee['project_kind']=='经营性' else 1
    def area_expr(base,band,forests=None,members=None):
        tests=[[('I','乔木林地'),('U','>=0.2')]]+[[('I',c)] for c in ['竹林地','苗圃地','采伐迹地','火烧迹地']] if band==10 else [[('I',c)] for c in ['国家特别规定灌木林地','一般灌木林地','疏林地','未成林造林地']]
        return '+'.join(totals.formula('area',base+t+([('L',f)] if f else []),members) for t in tests for f in (forests if forests is not None else [None])) or '0'
    doubled=[k for k,v in cfg['forest_map'].items() if v in FORESTS[:4]]
    for i,(label,members) in enumerate(groups_b):
        start=6+i*3
        merge(s,f'A{start}:A{start+2}',label)
        for j,owner in enumerate(OWNERS):
            row=start+j
            s['cells'][f'B{row}']='小计' if i and j==0 else owner
            base=[] if j==0 else [('K',owner)]
            totals.put(s,f'C{row}','area',base,members)
            s['cells'][f'E{row}']='='+area_expr(base,10,members=members)
            s['cells'][f'H{row}']='='+area_expr(base,6,members=members)
            items=[r for r in members if j==0 or r['own']==owner]
            if is_temp:
                for col_letter in ('D','F','G','I','J'):
                    s['cells'][f'{col_letter}{row}']=f'=IF(C{row}>0,0,"")'
                if items:
                    s['checks'][f'D{row}']=0
            else:
                known='+'.join(totals.formula('area',base+[('L',k)],members) for k in cfg['forest_map'])
                guard=f'AND(ABS(C{row}-E{row}-H{row})<0.00000001,ABS(C{row}-({known}))<0.00000001,ISNUMBER($F$6),ISNUMBER($I$6),$F$6>=0,$I$6>=0)'
                for band,ac,rate,fc in [(10,'E','F','G'),(6,'H','I','J')]:
                    if row!=6:s['cells'][f'{rate}{row}']=f'=${rate}$6'
                    extra=area_expr(base,band,doubled,members=members)
                    s['cells'][f'{fc}{row}']=f'=IF({guard},({ac}{row}+({extra}))*${rate}$6*{factor},"待核定")'
                s['cells'][f'D{row}']=f'=IF(AND(ISNUMBER(G{row}),ISNUMBER(J{row})),G{row}+J{row},"待核定")'
                amount=0;supported=True
                for r in items:
                    lc=r['land_class'];rate=10 if lc in ['竹林地','苗圃地','采伐迹地','火烧迹地'] or lc=='乔木林地' and r['values'][23]>=.2 else 6 if lc in ['国家特别规定灌木林地','一般灌木林地','疏林地','未成林造林地'] else None
                    if rate is None:supported=False;continue
                    amount+=r['area']*rate*factor*(2 if r['forest_category'] in doubled else 1)
                if supported:s['checks'][f'D{row}']=amount
    s['table_last']=5+len(groups_b)*3;s['last']=s['table_last']+8
    note_start=s['table_last']+1;note_end=note_start+7
    if is_temp:
        note_text=TEMP_FEE_NOTE
    else:
        area_scope='城市规划区内' if fee['urban_planning_area'] else '城市规划区外'
        mode_text='参考测算，不作为应缴金额' if fee['mode']=='reference' else '测算'
        note_text=(
            f'{PERM_FEE_HEADER}\n'
            f'本表用于永久使用林地森林植被恢复费{mode_text}，当前按{area_scope}{fee["project_kind"]}项目适用标准测算。'
            '标准列总计行为本表单价，适用政策或项目条件变化时应重新核定；未覆盖的地类或森林类别显示“待核定”。'
        )
    merge(s,f'A{note_start}:J{note_end}',note_text)
    s['alignments'].append([f'A{note_start}:J{note_end}','left','top'])
    s['style_rows']={str(row):7+((row-note_start)%4) for row in range(note_start,note_end+1)}
    if is_temp:
        s['formats']=[
            (f'C6:C{s["table_last"]}','0.0000;-0.0000;;@'),
            (f'E6:E{s["table_last"]}','0.0000;-0.0000;;@'),
            (f'H6:H{s["table_last"]}','0.0000;-0.0000;;@'),
            (f'D6:D{s["table_last"]}','0'),
            (f'F6:G{s["table_last"]}','0'),
            (f'I6:J{s["table_last"]}','0'),
        ]
    else:
        s['formats']=[(f'C6:J{s["table_last"]}','0.0000;-0.0000;;@'),(f'F6:F{s["table_last"]}','0;-0;;@'),(f'I6:I{s["table_last"]}','0;-0;;@')]
    return s


def number_format(sheet, index):
    styles=sheet['styles'];xf=styles.find('s:cellXfs',NS)[index]
    nf=int(xf.attrib.get('numFmtId',0))
    return next((n.attrib['formatCode'] for n in styles.findall('s:numFmts/s:numFmt',NS)
                 if int(n.attrib['numFmtId'])==nf),{0:'General',1:'0',2:'0.00',49:'@'}.get(nf,str(nf)))


def style_signature(sheet, index):
    st=sheet['styles'];xf=deepcopy(st.find('s:cellXfs',NS)[index])
    for key, group in [('fontId','fonts'),('fillId','fills'),('borderId','borders')]:
        idx=int(xf.attrib.pop(key,'0'));xf.set(key,ET.tostring(st.find('s:'+group,NS)[idx],encoding='unicode'))
    nf=int(xf.attrib.get('numFmtId','0'))
    if nf>=164:
        formats=st.find('s:numFmts',NS)
        xf.set('numFmtId',next(x.attrib['formatCode'] for x in formats if int(x.attrib['numFmtId'])==nf))
    xf.attrib.pop('xfId',None)
    return ET.tostring(xf,encoding='unicode')


def template_fonts(payload, template):
    """Restore explicit fonts after cross-workbook copying of named Excel styles."""
    for s in payload:
        ref=template[s['name']];styles=ref['styles']
        def point(address):
            letters=address.rstrip('0123456789');n=0
            for char in letters:n=n*26+ord(char)-64
            return n,int(address[len(letters):])
        merged=[]
        for node in ref['xml'].findall('s:mergeCells/s:mergeCell',NS):
            a,b=node.attrib['ref'].split(':');merged.append((*point(a),*point(b),a))
        groups={}
        for row in range(1,s['last']+1):
            rr=s.get('style_rows',{}).get(str(row),row if row<=s['head'] else s['head']+1)
            run=None;start=1
            for c in range(1,s['cols']+2):
                signature=None
                if c<=s['cols']:
                    cc=c
                    address=next((a for x1,y1,x2,y2,a in merged if x1<=cc<=x2 and y1<=rr<=y2),f'{col(cc)}{rr}')
                    idx=ref['cells'].get(address,{}).get('style',0)
                    xf=styles.find('s:cellXfs',NS)[idx]
                    font=styles.find('s:fonts',NS)[int(xf.attrib.get('fontId',0))]
                    def attr(tag,default):
                        node=font.find('s:'+tag,NS)
                        return node.attrib.get('val',default) if node is not None else default
                    signature=(attr('name','宋体'),float(attr('sz',8)),font.find('s:b',NS) is not None and attr('b','1') not in ('0','false'),font.find('s:i',NS) is not None and attr('i','1') not in ('0','false'))
                if c==1:run=signature
                elif signature!=run:
                    groups.setdefault(run,[]).append(f'{col(start)}{row}:{col(c-1)}{row}')
                    start=c;run=signature
        s['font_formats']=[]
        for signature,ranges in groups.items():
            chunk=[]
            for address in ranges:
                if len(','.join(chunk+[address]))>200:
                    s['font_formats'].append([','.join(chunk),*signature]);chunk=[]
                chunk.append(address)
            if chunk:s['font_formats'].append([','.join(chunk),*signature])


def report_layout(payload, template):
    """Keep template headings and report dimensions; reports are ordinary worksheets."""
    template_fonts(payload,template)
    for s in payload:
        ref=template[s['name']]
        s['cells']['A1']=val(ref,'A1')
        if s['name']=='C.1':s['cells']['A21']=val(ref,'A21')
        s.setdefault('display_checks',{})


def addresses(area):
    def point(value):
        letters=value.rstrip('0123456789');x=0
        for ch in letters:x=x*26+ord(ch)-64
        return x,int(value[len(letters):])
    first,last=area.split(':') if ':' in area else (area,area)
    x1,y1=point(first);x2,y2=point(last)
    return [f'{col(x)}{y}' for y in range(y1,y2+1) for x in range(x1,x2+1)]


def report_source_address(spec, address):
    match=re.fullmatch(r'([A-Z]+)([0-9]+)',address);column,row=match.groups();row=int(row)
    row=spec.get('style_rows',{}).get(str(row),row if row<=spec['head'] else spec['head']+1)
    return f'{column}{row}'


def font_anchor(sheet, address):
    for node in sheet['xml'].findall('s:mergeCells/s:mergeCell',NS):
        if address in addresses(node.attrib['ref']):return node.attrib['ref'].split(':')[0]
    return address


def report_font_without_color(node):
    """Generated report fonts use automatic color; preserve all other font attributes."""
    node=deepcopy(node)
    for child in list(node):
        if child.tag=='{'+NS['s']+'}color':node.remove(child)
    return node


def restore_style_components(source, candidate, component="font", report_payload=None):
    """Repair Excel's saved style drift without resaving cached formulas.

    Clone cell styles, never mutate a shared style used by report/body cells.
    DOM serialization keeps namespace declarations referenced by mc:Ignorable.
    Touch input title fonts, fixed report borders, or mapped report fills only.
    All other differences remain subject to validate_candidate.
    """
    if Path(source).resolve() == Path(candidate).resolve():
        raise ValueError('Title font restoration requires a separate candidate')
    before, after = read_book(source), read_book(candidate)
    with zipfile.ZipFile(candidate) as archive:
        entries = archive.infolist()
        parts = {entry.filename: archive.read(entry) for entry in entries}
    styles = minidom.parseString(parts['xl/styles.xml'])
    uri = NS['s']
    table = styles.getElementsByTagNameNS(uri, component+'s')[0]
    xfs = styles.getElementsByTagNameNS(uri, 'cellXfs')[0]
    component_count = len(table.getElementsByTagNameNS(uri, component))
    xf_nodes = list(xfs.getElementsByTagNameNS(uri, 'xf'))
    component_ids, style_ids = {}, {}
    changed = 0

    def point(address):
        letters = address.rstrip('0123456789'); column = 0
        for char in letters:
            column = column * 26 + ord(char) - 64
        return column, int(address[len(letters):])

    targets={s['name']:s for s in report_payload} if report_payload is not None else dict.fromkeys(INPUT_NAMES)
    for name in targets:
        if name not in before:
            continue
        old, new = before[name], after[name]
        end = 'A1'
        for merge in old['xml'].findall('s:mergeCells/s:mergeCell', NS):
            if merge.attrib['ref'].startswith('A1:'):
                end = merge.attrib['ref'].split(':')[1]
        right, bottom = point(end)
        if report_payload is not None:right,bottom=targets[name]['cols'],targets[name]['head']
        document = minidom.parseString(parts[new['part']])
        cells = {c.getAttribute('r'): c for c in document.getElementsByTagNameNS(uri, 'c')}
        sheet_changed = False
        source_cells=old['cells']
        if report_payload is not None and component in ('fill','font'):
            spec=targets[name];bottom=spec['last'];source_cells={}
            for address in addresses(f'A1:{col(right)}{bottom}'):
                source_address=report_source_address(spec,address)
                if component=='font':source_address=font_anchor(old,source_address)
                source_cells[address]=old['cells'].get(source_address,{'style':0})
        for address, cell in source_cells.items():
            column, row = point(address)
            if column > right or row > bottom:
                continue
            if address not in new['cells']:
                raise ValueError(f'Missing style reference cell: {name}!{address}')
            old_xf = old['styles'].find('s:cellXfs', NS)[cell['style']]
            old_component_id = int(old_xf.attrib.get(component+'Id', 0))
            old_component = old['styles'].find('s:'+component+'s', NS)[old_component_id]
            if report_payload is not None and component=='font':
                old_component=report_font_without_color(old_component)
            new_style_id = new['cells'][address]['style']
            new_xf = new['styles'].find('s:cellXfs', NS)[new_style_id]
            new_component = new['styles'].find('s:'+component+'s', NS)[int(new_xf.attrib.get(component+'Id', 0))]
            if ET.tostring(old_component) == ET.tostring(new_component):
                continue
            if old_component_id not in component_ids:
                node = minidom.parseString(ET.tostring(old_component)).documentElement
                table.appendChild(styles.importNode(node, True))
                component_ids[old_component_id] = component_count
                component_count += 1
            key = (new_style_id, old_component_id)
            if key not in style_ids:
                xf = xf_nodes[new_style_id].cloneNode(True)
                xf.setAttribute(component+'Id', str(component_ids[old_component_id]))
                style_ids[key] = len(xf_nodes)
                xfs.appendChild(xf); xf_nodes.append(xf)
            cells[address].setAttribute('s', str(style_ids[key]))
            changed += 1; sheet_changed = True
        if sheet_changed:
            parts[new['part']] = document.toxml(encoding='utf-8')
    if not changed:
        return 0
    table.setAttribute('count', str(component_count))
    xfs.setAttribute('count', str(len(xf_nodes)))
    parts['xl/styles.xml'] = styles.toxml(encoding='utf-8')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=Path(candidate).parent, suffix='.xlsx', delete=False) as f:
            temporary = Path(f.name)
        with zipfile.ZipFile(temporary, 'w') as archive:
            for entry in entries:
                archive.writestr(entry, parts[entry.filename])
        os.replace(temporary, candidate)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return changed


def restore_input_title_fonts(source, candidate):
    return restore_style_components(source,candidate)


def restore_retained_styles(source, candidate):
    """Preserve retained cell styles and column defaults across Excel SaveAs."""
    before,after=read_book(source),read_book(candidate)
    reference=next(iter(after.values()))
    style_ids={style_signature(reference,i):i for i in range(len(reference['styles'].find('s:cellXfs',NS)))}
    with zipfile.ZipFile(candidate) as archive:
        entries=archive.infolist();parts={e.filename:archive.read(e) for e in entries}
    styles=minidom.parseString(parts['xl/styles.xml'])
    xfs=styles.getElementsByTagNameNS(NS['s'],'cellXfs')[0]
    def import_style(old,index):
        source_xf=old['styles'].find('s:cellXfs',NS)[index]
        xf=styles.importNode(minidom.parseString(ET.tostring(source_xf)).documentElement,True)
        xf.setAttribute('xfId','0')
        for component in ('font','fill','border'):
            table=styles.getElementsByTagNameNS(NS['s'],component+'s')[0]
            element=old['styles'].find('s:'+component+'s',NS)[int(source_xf.attrib.get(component+'Id',0))]
            index=len(table.getElementsByTagNameNS(NS['s'],component))
            table.appendChild(styles.importNode(minidom.parseString(ET.tostring(element)).documentElement,True))
            table.setAttribute('count',str(index+1));xf.setAttribute(component+'Id',str(index))
        number=int(source_xf.attrib.get('numFmtId',0))
        if number>=164:
            tables=styles.getElementsByTagNameNS(NS['s'],'numFmts')
            if not tables:
                table=styles.createElementNS(NS['s'],'numFmts');styles.documentElement.insertBefore(table,styles.documentElement.firstChild)
            else:table=tables[0]
            nodes=table.getElementsByTagNameNS(NS['s'],'numFmt');number=max([163]+[int(n.getAttribute('numFmtId')) for n in nodes])+1
            element=styles.createElementNS(NS['s'],'numFmt');element.setAttribute('numFmtId',str(number))
            element.setAttribute('formatCode',number_format(old,old['styles'].find('s:cellXfs',NS)[:].index(source_xf)))
            table.appendChild(element);table.setAttribute('count',str(len(nodes)+1));xf.setAttribute('numFmtId',str(number))
        index=len(xfs.getElementsByTagNameNS(NS['s'],'xf'));xfs.appendChild(xf);xfs.setAttribute('count',str(index+1))
        return index
    for name,old in before.items():
        if name in REPLACED_NAMES:continue
        with zipfile.ZipFile(source) as archive:original=minidom.parseString(archive.read(old['part']))
        old_cols=original.getElementsByTagNameNS(NS['s'],'cols')
        doc=minidom.parseString(parts[after[name]['part']])
        def mapped_style(index):
            signature=style_signature(old,index)
            if signature not in style_ids:style_ids[signature]=import_style(old,index)
            return style_ids[signature]
        if old_cols:
            current=doc.getElementsByTagNameNS(NS['s'],'cols')
            if not current:raise ValueError(f'Missing preserved column definitions: {name}')
            columns=doc.importNode(old_cols[0],True)
            for column in columns.getElementsByTagNameNS(NS['s'],'col'):
                if column.hasAttribute('style'):column.setAttribute('style',str(mapped_style(int(column.getAttribute('style')))))
            current[0].parentNode.replaceChild(columns,current[0])
        cells={c.getAttribute('r'):c for c in doc.getElementsByTagNameNS(NS['s'],'c')}
        for address,cell in old['cells'].items():
            if address not in cells:raise ValueError(f'Missing preserved cell: {name}!{address}')
            cells[address].setAttribute('s',str(mapped_style(cell['style'])))
        parts[after[name]['part']]=doc.toxml(encoding='utf-8')
    parts['xl/styles.xml']=styles.toxml(encoding='utf-8')
    temporary=Path(candidate).with_suffix('.tmp')
    with zipfile.ZipFile(temporary,'w') as archive:
        for entry in entries:archive.writestr(entry,parts[entry.filename])
    os.replace(temporary,candidate)


def remove_external_links(path):
    """Remove Excel's transient template-copy external-link package parts."""
    path=Path(path)
    with zipfile.ZipFile(path) as archive:
        entries=archive.infolist();parts={e.filename:archive.read(e) for e in entries}
    external=[name for name in parts if name.startswith('xl/externalLinks/')]
    if not external:return
    workbook=ET.fromstring(parts['xl/workbook.xml'])
    for node in list(workbook.findall('s:externalReferences',NS)):
        workbook.remove(node)
    rels=ET.fromstring(parts['xl/_rels/workbook.xml.rels'])
    for node in list(rels):
        if 'externalLink' in node.attrib.get('Target',''):
            rels.remove(node)
    content=ET.fromstring(parts['[Content_Types].xml'])
    for node in list(content):
        if node.attrib.get('PartName','').startswith('/xl/externalLinks/'):
            content.remove(node)
    parts['xl/workbook.xml']=ET.tostring(workbook,encoding='utf-8',xml_declaration=True)
    parts['xl/_rels/workbook.xml.rels']=ET.tostring(rels,encoding='utf-8',xml_declaration=True)
    parts['[Content_Types].xml']=ET.tostring(content,encoding='utf-8',xml_declaration=True)
    temporary=path.with_suffix(path.suffix+'.tmp')
    with zipfile.ZipFile(temporary,'w') as archive:
        for entry in entries:
            if entry.filename not in external:archive.writestr(entry,parts[entry.filename])
    os.replace(temporary,path)


def verify_report_borders(sheet, reference, cols, head):
    def border(sh,addr):
        xf=sh['styles'].find('s:cellXfs',NS)[sh['cells'].get(addr,{}).get('style',0)]
        return ET.tostring(sh['styles'].find('s:borders',NS)[int(xf.attrib.get('borderId',0))])
    for addr in addresses(f'A1:{col(cols)}{head}'):
        if addr in reference['cells'] and border(sheet,addr)!=border(reference,addr):
            raise ValueError(f'Report template border changed: {addr}')


def verify_preserved(before, after, retained):
    def xml_signature(node, normalize_view=False):
        if node is None:
            return None
        node=deepcopy(node)
        if normalize_view:
            for view in node.findall('.//s:sheetView',NS):
                view.attrib.pop('tabSelected',None)
            # ElementTree has no parent pointers; remove selections explicitly.
            for view in node.findall('.//s:sheetView',NS):
                for child in list(view):
                    if child.tag == '{%s}selection' % NS['s']:
                        view.remove(child)
        return ET.tostring(node)

    for sn in retained:
        x,y=before[sn],after[sn]
        keys=set(x['cells'])|set(y['cells'])
        cache={}
        for key in keys:
            a=x['cells'].get(key,{'value':None,'formula':None,'style':0})
            b=y['cells'].get(key,{'value':None,'formula':None,'style':0})
            if a['value']!=b['value'] or a['formula']!=b['formula']: raise ValueError(f'Preserved cell changed: {sn}!{key}')
            pair=(a['style'],b['style'])
            if pair not in cache:cache[pair]=style_signature(x,pair[0])==style_signature(y,pair[1])
            if not cache[pair]:raise ValueError(f'Preserved style changed: {sn}!{key}')
        for field in ('names','state'):
            if x.get(field)!=y.get(field):raise ValueError(f'Preserved sheet setting changed: {sn}/{field}')
        for tag in ['mergeCells','cols','dataValidations','conditionalFormatting','sheetViews','sheetProtection']:
            aa,bb=deepcopy(x['xml'].find('s:'+tag,NS)),deepcopy(y['xml'].find('s:'+tag,NS))
            if tag=='mergeCells':
                for node in (aa,bb):
                    if node is not None:node[:]=sorted(node,key=lambda n:n.attrib['ref'])
            if tag=='cols':
                for node,sh in [(aa,x),(bb,y)]:
                    if node is not None:
                        for c in node:
                            if 'style' in c.attrib:c.set('style',style_signature(sh,int(c.attrib['style'])))
            if tag=='sheetViews':
                left,right=xml_signature(aa,True),xml_signature(bb,True)
            else:
                left,right=xml_signature(aa),xml_signature(bb)
            if left!=right:raise ValueError(f'Preserved sheet setting changed: {sn}/{tag}')
        def rows(sh):return [(r.attrib['r'],r.attrib.get('ht'),r.attrib.get('hidden')) for r in sh['xml'].find('s:sheetData',NS)]
        if rows(x)!=rows(y):raise ValueError(f'Preserved row layout changed: {sn}')


def validate_candidate(source, candidate, payload):
    a,b=read_book(source),read_book(candidate)
    template=read_book(ROOT/'assets/report-headers.xlsx')
    retained=[n for n in a if n not in REPLACED_NAMES]
    if set(b)!=set(retained)|set(REPORT_NAMES):raise ValueError('Unexpected worksheet set')
    if [n for n in b if n in REPORT_NAMES] != REPORT_NAMES:raise ValueError('Unexpected report order')
    expected_order=[n for n in INPUT_NAMES if n in a]+REPORT_NAMES
    if list(b)[:len(expected_order)] != expected_order:raise ValueError('Unexpected input/report order')
    verify_preserved(a,b,retained)
    for s in payload:
        sh=b[s['name']]
        ref=template[s['name']]
        verify_report_borders(sh,ref,s['cols'],s['head'])
        fixed_merges={m.attrib['ref'] for m in ref['xml'].findall('s:mergeCells/s:mergeCell',NS)
                      if int(re.search(r'\d+$',m.attrib['ref']).group())<=s['head']}
        actual_merges={m.attrib['ref'] for m in sh['xml'].findall('s:mergeCells/s:mergeCell',NS)}
        if actual_merges!=fixed_merges|set(s['merges']):
            raise ValueError(f'Report merges changed: {s["name"]}')
        # Named-style collisions must not import source-workbook highlights.
        for addr in addresses(f'A1:{col(s["cols"])}{s["last"]}'):
            xf=sh['styles'].find('s:cellXfs',NS)[sh['cells'].get(addr,{}).get('style',0)]
            fill=sh['styles'].find('s:fills',NS)[int(xf.attrib.get('fillId',0))]
            ref=template[s['name']];source_cell=ref['cells'].get(report_source_address(s,addr),{'style':0})
            source_xf=ref['styles'].find('s:cellXfs',NS)[source_cell['style']]
            source_fill=ref['styles'].find('s:fills',NS)[int(source_xf.attrib.get('fillId',0))]
            if ET.tostring(fill)!=ET.tostring(source_fill):
                raise ValueError(f'Unexpected report fill: {s["name"]}!{addr}')
            font_cell=ref['cells'].get(font_anchor(ref,report_source_address(s,addr)),{'style':0})
            font_xf=ref['styles'].find('s:cellXfs',NS)[font_cell['style']]
            source_font=ref['styles'].find('s:fonts',NS)[int(font_xf.attrib.get('fontId',0))]
            font=sh['styles'].find('s:fonts',NS)[int(xf.attrib.get('fontId',0))]
            if ET.tostring(report_font_without_color(font))!=ET.tostring(report_font_without_color(source_font)):
                raise ValueError(f'Unexpected report font: {s["name"]}!{addr}')
        formats={addr:fmt for area,fmt in s['formats'] for addr in addresses(area)}
        for addr,fmt in formats.items():
            # Excel adds optional escaping when serializing custom number formats.
            actual=number_format(sh,sh['cells'].get(addr,{}).get('style',0))
            if actual.replace('\\','')!=fmt.replace('\\',''):
                raise ValueError(f'Number format mismatch: {s["name"]}!{addr}: {actual} != {fmt}')
        for row in s.get('style_rows',{}):
            xf=sh['styles'].find('s:cellXfs',NS)[sh['cells'][f'A{row}']['style']]
            align=xf.find('s:alignment',NS)
            if align is None or align.attrib.get('horizontal')!='left' or align.attrib.get('wrapText')!='1':
                raise ValueError(f'Note alignment changed: {s["name"]}!A{row}')
        for area,horizontal,vertical in s.get('alignments',[]):
            anchor=area.split(':',1)[0]
            xf=sh['styles'].find('s:cellXfs',NS)[sh['cells'][anchor]['style']]
            align=xf.find('s:alignment',NS)
            if align is None or align.attrib.get('horizontal')!=horizontal or align.attrib.get('vertical')!=vertical or align.attrib.get('wrapText')!='1':
                raise ValueError(f'Alignment changed: {s["name"]}!{anchor}')
        for addr,c in sh['cells'].items():
            if c['type']=='e' or (isinstance(c['value'],str) and c['value'].startswith('=')):raise ValueError(f'Formula error/text: {s["name"]}!{addr}')
        for addr,v in s['cells'].items():
            actual=sh['cells'].get(addr,{})
            if isinstance(v,str) and v.startswith('='):
                normalize_formula=lambda f:(f or '').replace("'A.1'!",'A.1!').replace("'内业处理表'!",'内业处理表!').replace("'B.7'!",'B.7!')
                # Native Excel already verifies every expanded formula on reopen.
                # XML shared-formula followers intentionally omit formula text.
                if not actual.get('shared_formula') and normalize_formula(actual.get('formula'))!=normalize_formula(v[1:]):raise ValueError(f'Formula was not preserved: {addr}')
            elif v in (None,'') and actual.get('value') in (None,''):
                continue
            elif actual.get('value') not in (v, '' if v is None else v):raise ValueError(f'Cell mismatch: {addr}')
        for addr,v in s['checks'].items():
            got=val(sh,addr)
            if not isinstance(got,(int,float)) or not math.isclose(got,v,rel_tol=1e-10,abs_tol=1e-9):raise ValueError(f'Total mismatch: {s["name"]}!{addr}: {got} != {v}')


def publish(manifest):
    m=json.loads(manifest.read_text(encoding='utf-8'));source=Path(m['source']);dest=Path(m['output']);candidate=manifest.parent/'candidate.xlsx'
    if digest(source)!=m['source_hash'] or digest(candidate)!=m['candidate_hash']:raise ValueError('Source or candidate changed since validation')
    if source==dest:
        # Windows refuses replacement while the user's Excel holds a lock.
        staging=None
        try:
            with tempfile.NamedTemporaryFile(prefix='.forestry-',suffix='.xlsx',dir=dest.parent,delete=False) as f:
                staging=Path(f.name);f.write(candidate.read_bytes())
            if digest(source)!=m['source_hash']:raise ValueError('Source changed immediately before publication')
            os.replace(staging,dest)
        finally:
            if staging is not None and staging.exists():staging.unlink()
    else:
        with dest.open('xb') as f:f.write(candidate.read_bytes())
    if digest(dest)!=m['candidate_hash']:raise ValueError('Published file differs')
    print(json.dumps({'published':str(dest),'records':m['records'],'area_ha':m['area_ha'],'volume_m3':m['volume_m3']},ensure_ascii=False))


def run_excel(job_path, validate_only=False, timeout=600):
    command=['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(ROOT/'scripts/excel_report.ps1'),'-Job',str(job_path)]
    try:
        subprocess.run(command+(['-ValidateOnly'] if validate_only else []),check=True,timeout=timeout)
    finally:
        # An interrupted PowerShell cannot execute its finally block. The same
        # script verifies PID + start time before cleaning only its own Excel.
        subprocess.run(command+['-CleanupOnly'],check=True,timeout=30)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('input',type=Path,nargs='?');ap.add_argument('--config',type=Path)
    ap.add_argument('--replace-sheets',action='store_true',help='Compatibility flag; report sheets are always rebuilt')
    args=ap.parse_args()
    if os.name!='nt':ap.error('Windows and desktop Excel are required')
    if not args.input or not args.config:ap.error('input and --config required')
    source=args.input.resolve(strict=True);output=source
    if source.suffix.lower()!='.xlsx':ap.error('Only .xlsx workbooks are supported')
    original=digest(source);book=read_book(source)
    if '内业处理表' not in book:ap.error('内业处理表 worksheet missing; finalize it manually before report generation')
    cfg=json.loads(args.config.read_text(encoding='utf-8-sig'))
    records=prepare(book,cfg);payload=build(records,cfg)
    report_layout(payload,read_book(ROOT/'assets/report-headers.xlsx'))
    stage=Path(tempfile.mkdtemp(prefix='forestry-summary-'))
    candidate=stage/'candidate.xlsx'
    job={'source':str(source),'template':str(ROOT/'assets/report-headers.xlsx'),'candidate':str(candidate),'stage':str(stage),'sheets':payload,'replace_names':sorted(REPLACED_NAMES),'input_names':[n for n in INPUT_NAMES if n in book]}
    job_path=stage/'job.json';job_path.write_text(json.dumps(job,ensure_ascii=False),encoding='utf-8-sig')
    run_excel(job_path)
    remove_external_links(candidate)
    restore_style_components(ROOT/'assets/report-headers.xlsx',candidate,'font',payload)
    restore_style_components(ROOT/'assets/report-headers.xlsx',candidate,'border',payload)
    restore_style_components(ROOT/'assets/report-headers.xlsx',candidate,'fill',payload)
    restore_retained_styles(source,candidate)
    validate_candidate(source,candidate,payload)
    run_excel(job_path,validate_only=True)
    if digest(source)!=original:raise ValueError('Source changed during generation')
    m={'source':str(source),'output':str(output),'source_hash':original,'candidate_hash':digest(candidate),'records':len(records),'area_ha':expected(records,'area'),'volume_m3':expected(records,'volume')}
    manifest=stage/'stage.json';manifest.write_text(json.dumps(m,ensure_ascii=False,indent=2),encoding='utf-8')
    blanks=[h for idx,h in [(32,'建设内容'),(33,'工程类别')] if any(r['values'][idx] in (None,'') for r in records)]
    publish(manifest)
    print(json.dumps({'updated':str(source),'records':len(records),'area_ha':m['area_ha'],'volume_m3':m['volume_m3'],'blank_fields':blanks},ensure_ascii=False))


if __name__=='__main__':main()
