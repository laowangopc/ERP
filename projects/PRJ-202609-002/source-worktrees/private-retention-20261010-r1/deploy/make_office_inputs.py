"""Generate fictional originals after source freeze; no apps/DBs/OCR/network.

Requires the isolated candidate's Pillow/PyMuPDF/openpyxl, never global install.
Every output is new; the tool refuses an existing directory and preserves all
previous fixtures. The same invoice deliberately appears as PNG/JPG/scan PDF.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

BASE=Path(__file__).resolve().parents[1]


def generate(output,candidate):
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from office_demo import local,verify
    output=local(output)
    candidate=verify(candidate)
    sys.path.insert(0,str(candidate/'runtime-extra/python'))
    # Explicit imports are inside the generator, so static checks do not load
    # image/spreadsheet engines or accidentally create any test outputs.
    from PIL import Image,ImageDraw,ImageFont
    import fitz
    from openpyxl import Workbook
    plan_path=BASE/'tests/fixtures/office-synthetic-plan.json'
    plan=json.loads(plan_path.read_text(encoding='utf-8'))
    if plan['authorization']!='synthetic-only' or plan['real_data'] is not False:raise ValueError('Synthetic plan required')
    output.mkdir(parents=True,exist_ok=False)
    font_file=Path(os.environ['WINDIR'])/'Fonts/msyh.ttc'
    font=ImageFont.truetype(str(font_file),48)
    documents=plan['documents'];paths=[]
    for item in documents:
        lines=['虚构票据演示 · 无经济效力', '发票' if item['kind']=='invoice' else '收据',
            '票据编号：'+item['number'],'开票日期：'+item['date'],
            '购买方：虚构研发一部','销售方：虚构办公供应商',
            '项目名称：'+item['purpose'],'价税合计（小写）：￥'+item['amount'],
            '仅供本地合成业务验收，不得用于报销']
        image=Image.new('RGB',(1800,1200),'white');draw=ImageDraw.Draw(image)
        for index,line in enumerate(lines):draw.text((90,60+index*115),line,fill='black',font=font)
        stem=item['id'];png=output/(stem+'.png');image.save(png);paths.append(png)
        jpg=output/(stem+'.jpg');image.save(jpg,quality=94);paths.append(jpg)
        document=fitz.open();page=document.new_page(width=900,height=600)
        page.insert_image(page.rect,stream=png.read_bytes())
        scanned=output/(stem+'-scanned.pdf');document.save(scanned,deflate=True);document.close();paths.append(scanned)
        if scanned.stat().st_size>4_000_000:raise ValueError('Synthetic scan exceeds the native upload bound')
        document=fitz.open();page=document.new_page(width=900,height=600)
        page.insert_textbox(fitz.Rect(45,30,860,580),'\n\n'.join(lines),fontname='china-s',fontsize=23)
        text_pdf=output/(stem+'-text.pdf');document.save(text_pdf);document.close();paths.append(text_pdf)
    book=Workbook();sheet=book.active;sheet.title='虚构报销清单'
    sheet.append(['单据编号','票号','单据类型','业务日期','用途','金额'])
    # Decimal text is intentional: no binary floating point or formulas become
    # business facts without the UI's row/column review and native validation.
    for item in documents:sheet.append([item['id'],item['number'],item['kind'],item['date'],item['purpose'],item['amount']])
    sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
    for key in ('A','B','C','D','E','F'):sheet.column_dimensions[key].width=26
    excel=output/'TEST-虚构报销清单.xlsx';book.save(excel);book.close();paths.append(excel)
    (output/'input-plan.json').write_bytes(plan_path.read_bytes());paths.append(output/'input-plan.json')
    manifest={'schema':'prj002-office-synthetic-inputs/1','authorization':'synthetic-only','source_plan_sha256':sha256(plan_path.read_bytes()).hexdigest(),
        'font_sha256':sha256(font_file.read_bytes()).hexdigest(),'business_app_started':False,'ocr_executed':False,
        'files':{path.name:{'size':path.stat().st_size,'sha256':sha256(path.read_bytes()).hexdigest()} for path in paths}}
    (output/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    return {'files':len(paths),'path':str(output),'synthetic_only':True}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--candidate',type=Path,required=True);args=parser.parse_args()
    print(json.dumps(generate(args.output,args.candidate),ensure_ascii=True))
