"""Parse only owner question text into a disclosed 1–12 month window, never provider output."""
import re
from core.finance_forecast import periods

DATE=re.compile(r'(?<!\d)(\d{4})[-/.年](\d{1,2})(?:月)?(?!\d)')
BARE=re.compile(r'(?<!\d)(\d{1,2})月(?!\d)')
COUNT=re.compile(r'(?:未来|接下来|随后|往后|查看|看)(\d+(?:\.\d+)?|[一二两三四五六七八九十百]+)个?月')
CHINESE={'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9,'十':10,'十一':11,'十二':12}


def forecast_window(question, today):
    if not isinstance(question,str) or not 2<=len(question.strip())<=2000:
        raise ValueError('请说明要核对的资金计划和月份。')
    text=re.sub(r'\s+','',question)
    dates=[(match,f'{int(match[1]):04d}-{int(match[2]):02d}') for match in DATE.finditer(text)]
    bare=False
    if not dates:
        dates=[(match,f'{today.year:04d}-{int(match[1]):02d}') for match in BARE.finditer(text)]
        bare=True
    if len(dates)>2:raise ValueError('问题中有多个日期，请只指定一个起始月份或连续的月份范围。')
    for _,period in dates:periods(period,1)
    start=dates[0][1] if dates else today.strftime('%Y-%m')
    requested=[]
    for match in COUNT.finditer(text):
        raw=match[1];value=int(raw) if raw.isascii() and raw.isdigit() else CHINESE.get(raw)
        if value is None or not 1<=value<=12:raise ValueError('请查看 1 至 12 个整月的资金计划。')
        requested.append(value)
    if len(set(requested))>1:raise ValueError('问题中的查看月数不一致，请先确认一个月份范围。')
    count=requested[0] if requested else None
    if re.search(r'(?:未来|接下来|随后|往后)(?:\d+|[一二两三四五六七八九十百]+)年',text):
        raise ValueError('请把资金预测范围写为最多 12 个月，例如“未来十二个月”。')
    if len(dates)==2:
        middle=text[dates[0][0].end():dates[1][0].start()]
        if not any(word in middle for word in ('到','至','~','—','-')):
            raise ValueError('问题中有两个不同月份，请写明起始月份或连续范围。')
        end=dates[1][1]
        y,m=map(int,start.split('-'));ey,em=map(int,end.split('-'))
        if bare and ey==y and em<m:ey+=1
        range_count=(ey-y)*12+em-m+1
        if count is not None and count!=range_count:
            raise ValueError('起止月份与查看月数不一致，请先核对范围。')
        count=range_count
    elif '年底' in text:
        end_count=13-int(start[5:])
        if count is not None and count!=end_count:raise ValueError('“到年底”与查看月数不一致，请先核对范围。')
        count=end_count
    count=count if count is not None else 6
    sequence=periods(start,count)
    return {'start_period':start,'months':count,'end_period':sequence[-1],
            'scope_note':f'按 {start} 至 {sequence[-1]} 的 {count} 个月核对；月份取自你的问题，未指定时使用本月起六个月。'}
