import ssl
"""Аренда электровелосипедов: сервер Telegram mini app.
Вся бизнес-логика (периоды, неустойка, отсрочки, оплаты, возвраты) считается здесь, интерфейс только показывает и вызывает действия."""
import os,re,json,hmac,hashlib,sqlite3,threading,time,secrets,urllib.request,urllib.error,urllib.parse,datetime as dt
from calendar import monthrange
from decimal import Decimal,ROUND_HALF_UP,InvalidOperation
from html import escape
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from pathlib import Path
TOK=os.environ['BOT_TOKEN'];OWNER=int(os.environ['OWNER_ID'])
MSK=dt.timezone(dt.timedelta(hours=3));L=threading.RLock()
DATA=os.environ.get('DATA_DIR','/data');BK=DATA+'/backups';os.makedirs(BK,exist_ok=True)
STATIC_DIR=Path(__file__).resolve().with_name('static')
TGB=os.environ.get('TG_BASE','https://api.telegram.org')
TQB=os.environ.get('TOCHKA_BASE','https://enter.tochka.com/uapi');MOCK=os.environ.get('TOCHKA_MOCK')=='1'
db=sqlite3.connect(DATA+'/app.db',check_same_thread=False)
db.executescript("create table if not exists docs(id text primary key,kind text,data text);create table if not exists log(ts text,act text,id text,old text,new text);"
"create table if not exists inv(tok text primary key,client text,exp real);create table if not exists bind(tg integer primary key,client text);create table if not exists ntf(k text primary key)")
FAIL={};TRY={};UN={};BOT=[os.environ.get('BOT_USERNAME','').lstrip('@') or None]
HD={'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','Strict-Transport-Security':'max-age=31536000',
'Content-Security-Policy':"default-src 'self'; script-src 'self' 'unsafe-inline' https://telegram.org; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'self' https://*.telegram.org"}
KINDS=('cfg','admin','client','bike','rent','exp','qr','unk','req','bill')
PERMS=('rent_issue','rent_return','rent_rates','rent_note','rent_contract','rent_date','rent_pause','rent_swap','seize',
       'pay_accept','partial','bill','pay_qr','pay_review','pay_delete','defer_manual','defer_requests','pen_toggle','pen_waive',
       'client_edit','client_archive','client_block','client_access','bike_edit','bike_status','exp','reports')
LEGACY_PERMS={
    'rents':('rent_issue','rent_return','rent_rates','rent_note','rent_contract'),
    'pay':('pay_accept','pay_qr','pay_review'),
    'defer':('defer_manual','defer_requests'),
    'pen':('pen_toggle','pen_waive'),
    'clients':('client_edit','client_archive','client_block','client_access'),
    'bikes':('bike_edit','bike_status'),
}
GRACE_DAYS=2
PARTIAL_PAYMENT_DAYS=2
QR_RECONCILE_DAYS=2
MAX_SCHEDULE_SHIFT=100000
BASE_TERMS=('w','m')
TERM_DAYS={'w':7,'w2':14,'w3':21,'m':30}
DEFAULT_RATES={'w':3700,'w2':7300,'w3':10800,'m':15000}
OFFLINE_FEES=('cash_tax','cash_receipt','transfer_tax','transfer_receipt')
DEF={'week':DEFAULT_RATES['w'],'month':DEFAULT_RATES['m'],'renewal_rates':DEFAULT_RATES,
'pen':5,'grace':GRACE_DAYS,'archdays':30,'cphone':'','ctg':'','cmax':'','tax':7,'acq':0,'receipt':0,'cdef':0,'nown':False,'ncli':False,
'cats':['Ремонт','Запчасти','Обслуживание','Реклама','Зарплата','Аренда помещения','Прочее'],**dict.fromkeys(OFFLINE_FEES,0)}
ID=re.compile(r'[a-z0-9]{1,16}')
D=dt.date.fromisoformat
class Bad(Exception):pass
class Dup(Exception):pass
def now():return dt.datetime.now(MSK)
def today():return now().date()
def nid():return secrets.token_hex(5)
def cash(n):return float(Decimal(str(n)).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP))
def percent(amount,rate,days=1):return cash(Decimal(str(amount))*Decimal(str(rate))*days/100)
def rub(n):return f'{cash(n):,.2f}'.rstrip('0').rstrip('.').replace(',',' ').replace('.',',')+' ₽'
def dm(d):return (D(d) if isinstance(d,str) else d).strftime('%d.%m')
def digits(p):return re.sub(r'\D','',p or '')[-10:]
def num(x,lo=0,hi=10**8):
    try:v=Decimal(str(x))
    except (InvalidOperation,ValueError):raise Bad('Неверное число')
    if not v.is_finite():raise Bad('Неверное число')
    if not Decimal(str(lo))<=v<=Decimal(str(hi)):raise Bad('Число вне допустимого диапазона')
    return cash(v)
def integer(x,lo=0,hi=400):
    try:v=Decimal(str(x))
    except (InvalidOperation,ValueError):raise Bad('Нужно целое число')
    if not v.is_finite() or not lo<=v<=hi or v!=v.to_integral_value():raise Bad('Нужно целое число в допустимом диапазоне')
    return int(v)
def rate_prices(values):
    if not isinstance(values,dict) or set(values)!=set(TERM_DAYS):raise Bad('Укажите все четыре цены')
    return {term:num(values[term],1) for term in TERM_DAYS}
def day(x):
    try:return D(str(x))
    except Exception:raise Bad('Неверная дата')
def txt(x,n=200):return str(x or '').strip()[:n]
def admin_permissions(values):
    return [p for p in PERMS if p in values or any(k in values and p in group for k,group in LEGACY_PERMS.items())]
def chat_url(raw,telegram=False):
    value=txt(raw,2048)
    if not value:return ''
    if telegram and '://' not in value:
        if value.lower().startswith(('t.me/','telegram.me/')):value='https://'+value
        elif re.fullmatch(r'@?[\w+/-]+(?:\?[^\s:]*)?',value):value='https://t.me/'+value.lstrip('@')
    try:
        p=urllib.parse.urlsplit(value)
        if p.scheme=='https' and p.hostname and p.port!=0 and p.username is None and not re.search(r'[\s\x00-\x1f\\]',value):
            return value
    except ValueError:pass
    return ''
def contact_data(c):
    return {'cphone':c['cphone'],'ctg':chat_url(c['ctg'],telegram=True),'cmax':chat_url(c['cmax'])}
# ---------- хранилище ----------
def row(i):
    r=db.execute('select kind,data from docs where id=?',(i,)).fetchone();return r and (r[0],json.loads(r[1]))
def doc(i):
    r=row(i);return r and r[1]
def kind(k):return [(i,json.loads(d)) for i,d in db.execute('select id,data from docs where kind=?',(k,))]
def save(i,k,d):db.execute('insert or replace into docs values(?,?,?)',(i,k,json.dumps(d,ensure_ascii=False)))
def write_log(action,by,i,old=None,new=None):
    def encode(x):
        if not x:return None
        d={a:b for a,b in x.items() if a!='img'}
        if i=='cfg' and d.get('tochka'):d['tochka']={**d['tochka'],'jwt':'***','hook':'***'}
        return json.dumps(d,ensure_ascii=False)
    db.execute('insert into log values(?,?,?,?,?)',(now().isoformat(),action+('@'+by if by else ''),i,encode(old),encode(new)))
def put(i,k,d,act,who,old=None,audit=None):
    d['_v']=(old or {}).get('_v',0)+1;save(i,k,d)
    write_log(act,who,i,old,{**d,'_audit':audit} if audit else d)
def cfg():return {**DEF,**(doc('cfg') or {}),'grace':GRACE_DAYS,'cdef':0}
# ---------- Telegram ----------
def who(init):
    try:
        q=dict(urllib.parse.parse_qsl(init));h=q.pop('hash')
        s='\n'.join(f'{k}={q[k]}' for k in sorted(q))
        key=hmac.new(b'WebAppData',TOK.encode(),hashlib.sha256).digest()
        if hmac.compare_digest(hmac.new(key,s.encode(),hashlib.sha256).hexdigest(),h) and -30<=time.time()-int(q['auth_date'])<86400:
            u=json.loads(q['user']);uid=u['id']
            if type(uid) is not int or not 0<uid<2**52:return None
            UN[uid]=str(u.get('username') or '')[:40];return uid
    except Exception:pass
def tg(method,data,timeout=20):
    request=urllib.request.Request(f'{TGB}/bot{TOK}/{method}',json.dumps(data).encode(),{'Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=timeout) as response:
        return json.load(response)
def _send(chat,t):
    try:tg('sendMessage',{'chat_id':chat,'text':t})
    except Exception as e:print('send',e)
def push(chat,t):threading.Thread(target=_send,args=(chat,t),daemon=True).start()
def say(t):
    if cfg().get('nown'):push(OWNER,t)
def tell(cid,t):
    if cfg().get('ncli'):
        for (g,) in db.execute('select tg from bind where client=?',(cid,)).fetchall():push(g,t)
def botname():
    if not BOT[0]:
        try:BOT[0]=tg('getMe',{})['result']['username']
        except Exception as e:print('getMe',e)
    return BOT[0]

# ---------- публичное меню бота ----------
BOT_INFO_CITY='Санкт-Петербург'
PUBLIC_PICKUP_ADDRESS='Санкт-Петербург, ул. Коллонтай, д. 52, корп. 2'
PRIVACY_TITLE='Политика обработки персональных данных'
PRIVACY_PATH='/privacy'
INFO_PATH='/info'
PRIVACY_URL='https://rent.volt-voyaj.ru'+PRIVACY_PATH
BOT_INFO_DEFAULTS={
    'name':'ИП Старчевский Максим Юрьевич',
    'inn':'781154545535',
    'ogrnip':'323784700210652',
    'phone':'+79217521054',
}
BOT_INFO_SECTIONS={
    'rates':'Тарифы',
    'payment':'Как платить',
    'handover':'Выдача и возврат',
    'details':'Реквизиты и документы',
    'contact':'Связаться',
}

def bot_info_data(settings):
    saved=settings.get('bot_info') or {}
    return {**BOT_INFO_DEFAULTS,**{key:value for key,value in saved.items() if value}}

def normalize_bot_info(values):
    if not isinstance(values,dict):raise Bad('Проверьте сведения для меню бота')
    info={field:txt(values.get(field),length) for field,length in (
        ('name',160),('inn',40),('ogrnip',40),('phone',30),('pickup',250),('email',200),('privacy',2048)
    )}
    if info['inn'] and not re.fullmatch(r'[0-9]{12}',info['inn']):
        raise Bad('ИНН ИП должен состоять из 12 цифр')
    if info['ogrnip'] and not re.fullmatch(r'[0-9]{15}',info['ogrnip']):
        raise Bad('ОГРНИП должен состоять из 15 цифр')
    info['phone']=re.sub(r'[()\s-]','',info['phone'])
    if info['phone'] and not re.fullmatch(r'\+?[0-9]{10,15}',info['phone']):
        raise Bad('Укажите телефон для связи в боте')
    if info['email'] and not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+',info['email']):
        raise Bad('Укажите рабочую электронную почту')
    if info['privacy'] and not chat_url(info['privacy']):
        raise Bad('Укажите HTTPS-ссылку на политику конфиденциальности')
    return info

def privacy_paragraphs(info):
    email=f' Рабочая почта {info["email"]}.' if info.get('email') else ''
    text=(STATIC_DIR/'privacy.txt').read_text(encoding='utf-8').strip()
    return [part.format(name=info['name'],inn=info['inn'],ogrnip=info['ogrnip'],city=BOT_INFO_CITY,
                        phone=info['phone'],email=email) for part in text.split('\n\n')]

def privacy_body(info):
    return ''.join(
        f'<h2>{escape(part[3:])}</h2>' if part.startswith('## ') else f'<p>{escape(part)}</p>'
        for part in privacy_paragraphs(info)
    )

def privacy_page(info):
    return public_page(PRIVACY_TITLE,privacy_body(info))

def public_page(title,body):
    return f'''<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Вольт Вояж</title>
<style>
    :root {{color-scheme:light; background:#f1f2ee; color:#1f2b28; font:16px/1.6 system-ui,sans-serif}}
    body {{margin:0; padding:clamp(12px,4vw,44px)}}
    main {{box-sizing:border-box; max-width:760px; margin:auto; padding:clamp(20px,5vw,48px);
        border-radius:24px; background:#fff; overflow-wrap:anywhere}}
    header p {{margin:0; color:#2f5d50; font-weight:750}}
    h1 {{font-size:clamp(1.55rem,5vw,2.3rem); line-height:1.15; margin:.35em 0 .8em}}
    h2 {{font-size:1.1rem; line-height:1.35; margin:1.45em 0 .45em}}
    p {{margin:.55em 0}}
    nav {{display:flex; flex-wrap:wrap; gap:.4rem 1rem; margin:1.25rem 0}}
    a {{color:#2f5d50; text-underline-offset:3px}}
    section {{border-top:1px solid #e2e8e3; padding-bottom:.75rem}}
    .policy {{margin-top:1rem; border-top:1px solid #e2e8e3; padding-top:1rem}}
    .policy summary {{cursor:pointer; font-weight:700; color:#2f5d50}}
</style>
</head>
<body>
<main><header><p>Вольт Вояж</p><h1>{title}</h1></header>{body}</main>
</body>
</html>'''

def privacy_bot_pages(info,limit=3200):
    pages=[]
    page=''
    for paragraph in privacy_paragraphs(info):
        part=paragraph.removeprefix('## ')
        if page and len(page)+len(part)+2>limit:
            pages.append(page)
            page=''
        while len(part)>limit:
            end=part.rfind(' ',0,limit+1)
            if end<=0:end=limit
            pages.append(part[:end])
            part=part[end:].lstrip()
        page+=('\n\n' if page else '')+part
    if page:pages.append(page)
    return pages

def bot_info_screen(settings,section,username,index=0):
    """Использует общие тарифы и публичные поля. Карточки клиентов не нужны."""
    info=bot_info_data(settings)
    actions=[]
    links=[]
    if username and re.fullmatch(r'[a-zA-Z0-9_]{5,32}',username):
        links.append([{'text':'Открыть кабинет аренды','url':f'https://t.me/{username}?startapp'}])
    if section=='rates':
        rates=settings['renewal_rates']
        amounts='\n'.join(f'{label} — {rub(rates[term])}' for term,label in (
            ('w','1 неделя'),('w2','2 недели'),('w3','3 недели'),('m','30 дней')
        ))
        body=(
            'Тарифы на аренду электровелосипеда\n\n'
            'В комплекте два аккумулятора, замок и багажник под термокороб. '
            'Минимальный срок аренды — 7 дней.\n\n'
            f'Базовые цены за весь срок:\n{amounts}\n\n'
            'Стоимость первого периода согласуем до подписания договора. Тариф вашей аренды и точную сумму продления видно в кабинете.'
        )
    elif section=='payment':
        body=(
            'Как оплатить аренду\n\n'
            'Первый период оплачивается при выдаче велосипеда после подписания письменного договора. '
            'Срок и стоимость первого периода указываются в договоре. Продление можно оплатить '
            'до окончания текущего оплаченного периода.\n\n'
            'Откройте кабинет, выберите доступный срок и проверьте сумму. '
            'Для онлайн-оплаты откройте платёжную страницу Точка Банка из кабинета и выберите доступный способ: карту или СБП. '
            'Если онлайн-оплата недоступна или платёж не отобразился, свяжитесь с нами.'
        )
    elif section=='handover':
        pickup=info.get('pickup') or PUBLIC_PICKUP_ADDRESS
        body=(
            'Выдача и возврат\n\n'
            f'Бесплатный самовывоз по предварительной записи. Адрес выдачи — {pickup.rstrip(".")}. '
            'Доставки нет. При выдаче вместе с вами проверим исправность велосипеда и объясним правила эксплуатации.\n\n'
            'Если планы изменились до выдачи, позвоните, чтобы отменить запись. Для досрочного возврата '
            'согласуйте время сдачи. Заявку также можно отправить из кабинета кнопкой «Планирую вернуть велосипед». '
            'Для одностороннего отказа от договора проката письменно предупредите нас не менее чем за 10 дней. '
            'По соглашению сторон велосипед можно сдать раньше.\n\n'
            'При досрочном возврате возвращаем оплату за оставшиеся оплаченные дни, начиная со дня, следующего '
            'за фактическим возвратом велосипеда. Сумма возврата равна стоимости оплаченного периода, '
            'делённой на число дней в нём и умноженной на число неиспользованных дней. '
            'Если оплачено 7 дней и велосипед сдан на третий день, возвращаем 4/7 оплаченной суммы.\n\n'
            f'По возврату оплаты свяжитесь с нами по телефону {info["phone"]}. '
            'Укажите номер договора, дату и сумму платежа. Возврат онлайн-оплаты оформляем по исходной операции.'
        )
    elif section=='details':
        body=(
            f'Реквизиты и документы\n\n{info["name"]}\nИНН {info["inn"]}\nОГРНИП {info["ogrnip"]}\n'
            f'{BOT_INFO_CITY}\nТелефон {info["phone"]}'
        )
        actions.append([{'text':'Политика обработки данных','callback_data':'rent_info:privacy'}])
        actions.append([{'text':'Читать политику в браузере','url':PRIVACY_URL}])
        published_copy=chat_url(info.get('privacy'))
        if published_copy and published_copy!=PRIVACY_URL:
            actions.append([{'text':'Копия политики на сайте','url':published_copy}])
    elif section=='privacy':
        pages=privacy_bot_pages(info)
        index=min(index,len(pages)-1)
        caption=f' · {index+1} из {len(pages)}' if len(pages)>1 else ''
        body=f'{PRIVACY_TITLE}{caption}\n\n{pages[index]}'
        navigation=[]
        if index:navigation.append({'text':'← Назад','callback_data':f'rent_info:privacy:{index-1}'})
        if index+1<len(pages):
            navigation.append({'text':'Дальше →','callback_data':f'rent_info:privacy:{index+1}'})
        if navigation:actions.append(navigation)
        actions.append([{'text':'К реквизитам','callback_data':'rent_info:details'}])
    elif section=='contact':
        contacts=contact_data(settings)
        rows=[f'Телефон {info["phone"]}',f'{BOT_INFO_CITY}. Выдача и возврат по записи.']
        if info.get('email'):rows.append('Почта '+info['email'])
        for key,label in (('cmax','Написать в МАКС'),('ctg','Написать в Telegram')):
            if contacts[key]:links.append([{'text':label,'url':contacts[key]}])
        body='Связаться с «Вольт Вояж»\n\n'+'\n'.join(rows)
    else:
        body=(
            'Вольт Вояж · аренда электровелосипедов\n\n'
            'Санкт-Петербург. Минимальный срок — 7 дней. Выберите раздел, чтобы узнать тарифы '
            'и условия аренды.\n\n'
            'Для первого входа в личный кабинет используйте персональную ссылку, которую получили при оформлении аренды.'
        )
    if section=='menu':
        actions.extend([{'text':label,'callback_data':'rent_info:'+key}] for key,label in BOT_INFO_SECTIONS.items())
    else:
        actions.append([{'text':'В главное меню','callback_data':'rent_info:menu'}])
        if section!='contact':actions.append([{'text':'Связаться','callback_data':'rent_info:contact'}])
    return body,{'inline_keyboard':actions+links}

RENTAL_DOCUMENTS={
    '/rental-agreement':('Типовой договор проката','rental-agreement.txt'),
    '/data-consent':('Согласие на обработку персональных данных','data-consent.txt'),
}

def rental_document_page(path,info):
    title,filename=RENTAL_DOCUMENTS[path]
    copy=(STATIC_DIR/filename).read_text(encoding='utf-8').strip()
    _,_,copy=copy.partition('\n\n')
    operator=f'{info["name"]}, ИНН {info["inn"]}, ОГРНИП {info["ogrnip"]}. Телефон {info["phone"]}.'
    intro=('Образец для ознакомления. Индивидуальные условия заполняются при подписании.'
           if path=='/rental-agreement' else 'Образец отдельного согласия. Открытие страницы не означает его предоставления.')
    sections=''.join(f'<p>{escape(part).replace(chr(10),"<br>")}</p>' for part in copy.split('\n\n'))
    return public_page(title,f'<p>{intro}</p><p>{escape(operator)}</p>{sections}'
                            f'<p><a href="{PRIVACY_PATH}">{PRIVACY_TITLE}</a></p>'
                            f'<p><a href="{INFO_PATH}">Условия проката</a></p>')

def rental_info_page(settings):
    sections=[]
    for key in BOT_INFO_SECTIONS:
        message,_=bot_info_screen(settings,key,None)
        heading,_,copy=message.partition('\n\n')
        paragraphs=''.join(f'<p>{escape(part).replace(chr(10),"<br>")}</p>' for part in copy.split('\n\n'))
        if key=='details':
            documents=''.join(f'<li><a href="{path}">{title}</a></li>'
                              for path,(title,_) in RENTAL_DOCUMENTS.items())
            paragraphs+=f'<ul>{documents}<li><a href="{PRIVACY_PATH}">{PRIVACY_TITLE}</a></li></ul>'
        sections.append(f'<section id="{key}"><h2>{escape(heading)}</h2>{paragraphs}</section>')
    navigation=''.join(f'<a href="#{key}">{escape(label)}</a>' for key,label in BOT_INFO_SECTIONS.items())
    info=bot_info_data(settings)
    phone=escape(info['phone'])
    policy=(f'<details class="policy" id="privacy"><summary>{PRIVACY_TITLE}</summary>'
            +privacy_body(info)+f'<p><a href="{PRIVACY_PATH}">Открыть отдельной страницей</a></p></details>')
    body=(f'<p>Санкт-Петербург. Выдача и возврат по записи.</p><p><a href="tel:{phone}">Позвонить {phone}</a></p>'
          f'<nav aria-label="Разделы">{navigation}</nav>'
          +''.join(sections)+policy)
    return public_page('Аренда электровелосипедов',body)

def handle_bot_info(update):
    callback=update.get('callback_query')
    index=0
    if callback:
        data=callback.get('data','')
        if not data.startswith('rent_info:'):return
        section,sep,page=data.removeprefix('rent_info:').partition(':')
        if section not in {'menu','privacy',*BOT_INFO_SECTIONS}:return
        if sep:
            if section!='privacy' or not re.fullmatch(r'[0-9]{1,6}',page):return
            index=int(page)
        message=callback.get('message') or {}
    else:
        message=update.get('message') or {}
        words=message.get('text','').split(maxsplit=1)
        if not words:return
        command=words[0]
        action,_,recipient=command.partition('@')
        if action not in ('/start','/help'):return
        if recipient and recipient.casefold()!=(BOT[0] or '').casefold():return
        section='menu'
    chat=message.get('chat') or {}
    if chat.get('type')!='private' or not chat.get('id'):return
    with L:settings=cfg()
    body,keyboard=bot_info_screen(settings,section,BOT[0],index)
    params={'chat_id':chat['id'],'text':body,'reply_markup':keyboard,
            'link_preview_options':{'is_disabled':True}}
    if callback:
        tg('answerCallbackQuery',{'callback_query_id':callback['id']})
        tg('editMessageText',{**params,'message_id':message['message_id']})
    else:tg('sendMessage',params)

def bot_info_job():
    """Опрос запускается только при отсутствии другого обработчика обновлений."""
    offset=None
    checked=False
    retry=5
    while True:
        try:
            if not checked:
                webhook=tg('getWebhookInfo',{})['result']
                if webhook.get('url'):
                    print('bot info: у бота уже настроен вебхук, опрос не запущен')
                    return
                checked=True
            options={'timeout':25,'allowed_updates':['message','callback_query']}
            if offset is not None:options['offset']=offset
            result=tg('getUpdates',options,timeout=35)['result']
            for update in result:
                try:handle_bot_info(update)
                except urllib.error.HTTPError as error:
                    # Повторное нажатие на ту же кнопку может вернуть 400 при обновлении сообщения.
                    if error.code!=400:print('bot info: ответ Telegram',error.code)
                except (OSError,ValueError,KeyError,TypeError) as error:
                    print('bot info:',type(error).__name__)
                offset=update['update_id']+1
            retry=5
            continue
        except urllib.error.HTTPError as error:
            print('bot info: опрос Telegram',error.code)
            if error.code in (401,404,409):return
        except (OSError,ValueError,KeyError,TypeError) as error:
            print('bot info: опрос Telegram',type(error).__name__)
        time.sleep(retry)
        retry=min(retry*2,60)

# ---------- расчёт аренды ----------
# Аренда: start — начало первого оплачиваемого периода; base — периоды, оплаченные до переноса;
# plan — смены цены/периода с номера периода k; once — цена на один период; defer — отсрочки {from,until}.
def recurring_plan(r,k):
    t,p=r['type'],r['price']
    for c in r.get('plan') or []:
        if c['k']<=k:t=c.get('type') or t;p=c['price']
    return t,(r.get('rates') or {}).get(t,p)
def plan(r,k):
    t,p=recurring_plan(r,k)
    initial=r.get('initial') if k==1 else None
    if initial:
        t,p=initial['term'],initial['price']
    once=(r.get('once') or {}).get(str(k))
    return t,p if once is None else once
def set_plan(r,k,period,price,date,by):
    r['plan']=[c for c in r.get('plan') or [] if c['k']<k]
    r['plan'].append({'k':k,'type':period,'price':price,'ts':str(date),'by':by})
def pstart(r,k):
    s=D(r['start'])+dt.timedelta(days=r.get('shift',0))
    durations={}
    j=r.get('base',0)+1
    for p in r.get('pays') or []:
        if p.get('term') in TERM_DAYS:durations[j]=TERM_DAYS[p['term']]
        j+=p.get('n',0)
    for j in range(1,k):
        s+=dt.timedelta(days=durations[j] if j in durations else TERM_DAYS[plan(r,j)[0]])
    for pause in r.get('rental_pauses') or []:
        if pause['k']<=k and pause.get('resume'):s+=rental_pause_shift(pause)
    return s
def paidn(r):return r.get('base',0)+sum(p.get('n',0) for p in r.get('pays') or [])
def next_rental_pause(r,k):
    return next((pause for pause in r.get('rental_pauses') or [] if pause['k']==k),None)
def pending_rental_pause(r,on):
    pause=next_rental_pause(r,paidn(r)+1)
    if pause and (not pause.get('resume') or on<D(pause['resume'])):return pause
def rental_pause_shift(pause):
    start=D(pause.get('effective_from') or pause['from'])
    return max(dt.timedelta(),D(pause['resume'])-start)

def rental_pause_start_range(r,k,pause,on):
    issued=D(r.get('issued') or r['start'])
    earliest=min(issued,on-dt.timedelta(days=7))
    if pause:
        earliest=min(earliest,D(pause['from']))
    earliest=max([earliest]+[
        D(window['resume']) for window in r.get('rental_pauses') or []
        if window['k']<k and window.get('resume')
    ])
    boundary=pstart(r,k)
    if pause and pause.get('resume'):
        boundary-=rental_pause_shift(pause)
    return earliest,boundary

def set_rental_pause_start(r,k,pause,value,on):
    earliest,boundary=rental_pause_start_range(r,k,pause,on)
    start=day(value or (pause['from'] if pause else boundary))
    if not earliest<=start<=boundary:
        raise Bad(f'Начало паузы можно выбрать с {dm(earliest)} по {dm(boundary)}.')
    effective=max(start,D(r.get('issued') or r['start']))
    updated={'k':k,'from':str(start),'prepaid_days':max(0,(boundary-effective).days)}
    if effective>start:
        updated['effective_from']=str(effective)
    return updated

def set_rental_resume(pause,b,on):
    start=D(pause['from'])
    duration=b.get('days')
    if duration not in (None,''):
        if b.get('resume'):raise Bad('Выберите длительность или дату возобновления.')
        resume=start+dt.timedelta(days=integer(duration,1,36500))
    else:
        resume=day(b['resume']) if b.get('resume') else None
    if resume and (resume<start or (resume==start and start!=on)):
        raise Bad('Дата возобновления должна быть позже первого дня паузы.')
    pause['resume']=str(resume) if resume else None

def renewed_after_first_term(r,on):
    """True/False для аренд с истёкшим первым сроком и доступной историей оплаты."""
    if r.get('imported') or r.get('base') or not r.get('start'):return None
    try:
        periods=[p['n'] for p in r.get('pays') or [] if p.get('n',0)>0]
        # До выбора срока при выдаче первая оплата могла покрывать несколько базовых периодов.
        first_periods=1 if r.get('initial') or not periods else periods[0]
        if first_periods>400 or pstart(r,first_periods+1)>on:return None
        return sum(periods)>first_periods
    except (KeyError,TypeError,ValueError,OverflowError):
        return None
def charged_days(r,first,last):
    """Дни начисления с вычетом объединения отсрочек, пауз и списанных дней."""
    if r.get('nopen') and not r.get('pen_pauses'):return 0
    start,end=first.toordinal(),last.toordinal()
    if r.get('waive'):start=max(start,D(r['waive']).toordinal()+1)
    if start>end:return 0
    excluded=[]
    for window in (r.get('defer') or [])+(r.get('pen_pauses') or []):
        left=max(start,D(window['from']).toordinal())
        right=min(end,D(window['until']).toordinal()) if window.get('until') else end
        if left<=right:excluded.append((left,right))
    count=end-start+1
    for left,right in sorted(excluded):
        left=max(left,start)
        if left<=right:
            count-=right-left+1
            start=right+1
    return count
def due_of(r,k,s):
    """День оплаты периода k, который начинается s: последний оплаченный день перед ним.
    Первый период оплачивается в день выдачи (не раньше)."""
    pause=next_rental_pause(r,k)
    if pause and pause.get('resume') and not pause.get('prepaid_days'):return s
    d=s-dt.timedelta(days=1)
    return max(d,D(r.get('issued') or r['start'])) if k==1 else d
def charge_rate_on(on):
    c=cfg()
    rates=c.get('pen_rates') or []
    return next((x['rate'] for x in reversed(rates) if D(x['from'])<=on),c['pen'])

def accrued_penalty(r,amount,first,last):
    if first>last or not amount:return 0
    c=cfg()
    rates=c.get('pen_rates') or [{'from':'0001-01-01','rate':c['pen']}]
    weighted=Decimal(0)
    for i,x in enumerate(rates):
        start=max(first,D(x['from']))
        end=min(last,D(rates[i+1]['from'])-dt.timedelta(days=1)) if i+1<len(rates) else last
        if start<=end:weighted+=Decimal(str(x['rate']))*charged_days(r,start,end)
    return cash(Decimal(str(amount))*weighted/100)

def pen(r,due,price,on):
    """Неустойка за период с днём оплаты due на дату on: ставка% от цены периода за каждый день просрочки,
    начиная с (льгота+1)-го дня. Не считаются дни отсрочки, списанные дни и аренды с отключённой неустойкой."""
    first=due+dt.timedelta(days=GRACE_DAYS+1)
    return accrued_penalty(r,price,first,on),charged_days(r,first,on)
def within_contract(r,end):
    return not r.get('contract_limit') or end<D(r['contract_limit'])

def check_contract_quote(r,quote):
    if not within_contract(r,D(quote['to'])):
        raise Bad('Этот период выходит за срок договора. Согласуйте новый договор с арендодателем.')

def owed(r,on,cnt=None):
    """Неоплаченные периоды, начиная с первого. cnt=None: все, чей день оплаты наступил (минимум один); иначе ровно cnt."""
    k=paidn(r)+1;s=pstart(r,k);out=[]
    while True:
        t,p=plan(r,k);du=due_of(r,k,s)
        fits=within_contract(r,s+dt.timedelta(days=TERM_DAYS[t]-1))
        if cnt is None and not fits:
            if not out:
                out.append({'k':k,'start':str(s),'type':t,'price':p,'pen':0,'days':0,'due':False,'pay':str(du)})
            break
        if cnt is None and out and du>on:break
        pe,dd=pen(r,du,p,on)
        out.append({'k':k,'start':str(s),'type':t,'price':p,'pen':pe,'days':dd,'due':du<=on,'pay':str(du)})
        if cnt and len(out)==cnt:break
        s+=dt.timedelta(days=TERM_DAYS[t]);k+=1
    return out
def rental_anniversary(r):
    issued=D(r.get('issued') or r['start'])
    try:return issued.replace(year=issued.year+1)
    except ValueError:return issued.replace(year=issued.year+1,day=28)

def rstate(r,on=None):
    on=on or today()
    if r.get('status')!='active':return {'debt':r.get('debt',0)}
    waiting=r.get('waiting')
    if waiting:on=min(on,D(waiting))
    pause=pending_rental_pause(r,on)
    effective=min(on,D(pause['from'])-dt.timedelta(days=1)) if pause and not pause.get('resume') else on
    o=owed(r,effective)
    du=[x for x in o if x['due'] and (not (waiting or pause) or D(x['start'])<=effective)]
    n=o[0];nd=D(n['pay'])
    term_blocked=not within_contract(r,D(n['start'])+dt.timedelta(days=TERM_DAYS[n['type']]-1))
    df=max((x['until'] for x in r.get('defer') or [] if D(x['from'])<=on<=D(x['until'])),default=None)
    basetype,baseprice=recurring_plan(r,n['k'])
    accrued=cash(sum(x['price']+x['pen'] for x in du))
    discount=min(pending_discount(r).get('amt',0),du[0]['price']) if du else 0
    debts=dstate(r,on)
    boundary=next_rental_pause(r,n['k'])
    paid_end=D(pause['from'] if pause else n['start'])-dt.timedelta(days=1)
    return {'next':n['pay'],'start':n['start'],'nprice':n['price'],'ntype':n['type'],
            'firstterm':n['type'] if n['k']==1 and r.get('initial') else None,'basetype':basetype,'baseprice':baseprice,
            'term_blocked':term_blocked,'late':0 if term_blocked or pause else max(0,(on-nd).days),'left':(nd-on).days,
            'pen':cash(sum(x['pen'] for x in du)),'debt':accrued,'rent_due':cash(accrued-discount),
            'due_total':cash(accrued-discount+debts['dl_due']),'due_n':len(du),'defer':df,'paid':paidn(r),
            'anniversary':str(rental_anniversary(r)),'until':str(paid_end),'pdays':max(0,(paid_end-on).days+1),'pfrom':str(nd+dt.timedelta(days=GRACE_DAYS+1)),'nopen':bool(r.get('nopen')),
            'pause':{**pause,'active':D(pause['from'])<=on} if pause else None,'resume_due':bool(boundary and boundary.get('resume') and not boundary.get('prepaid_days')),
            **debts}
# Долг активной аренды (частичная оплата): r['dl'] — список {id,amt,due,pen,pdate}. pen — уже начисленная и зафиксированная неустойка,
# pdate — день последней фиксации (дальше неустойка считается с pdate+1).
def partial_debt_due(due, paid_on):
    """Доплата через два дня в пределах первых четырёх дней просрочки."""
    if paid_on > due + dt.timedelta(days=GRACE_DAYS):
        return paid_on
    return max(due, paid_on) + dt.timedelta(days=PARTIAL_PAYMENT_DAYS)

def debt_penalty_start(debt):
    if debt.get('pen_from'):
        return D(debt['pen_from'])
    # Для долгов из старых версий сохраняем срок начисления, согласованный при оплате.
    return D(debt['due']) + dt.timedelta(days=GRACE_DAYS+1)

def daccr(r,it,on):
    """Неустойка по долгу, набежавшая после последней фиксации: ставка% от остатка за каждый день после срока и льготных дней."""
    d=debt_penalty_start(it)
    if it.get('pdate'):d=max(d,D(it['pdate'])+dt.timedelta(days=1))
    return accrued_penalty(r,it['amt'],d,on)
def dstate(r,on):
    its=r.get('dl') or []
    if not its:return {'dl':0,'dl_due':0,'dpen':0,'dprin':0}
    penalties=[it.get('pen',0)+daccr(r,it,on) for it in its]
    pen=cash(sum(penalties));amt=cash(sum(it['amt'] for it in its));due=min(D(it['due']) for it in its)
    due_amount=sum(it['amt']+pe for it,pe in zip(its,penalties) if D(it['due'])<=on)
    return {'dl':cash(amt+pen),'dl_due':cash(due_amount),'dpen':pen,'dprin':amt,'ddue':str(due),'dlate':max(0,(on-due).days),
            'dpfrom':str(min(debt_penalty_start(it) for it in its))}
def pay_dl(r,amt,on,allocation=None):
    """Гасит долг суммой amt: сначала фиксирует неустойку, затем гасит неустойку и сам долг (самые ранние первыми). Возвращает остаток."""
    its=sorted(r.get('dl') or [],key=lambda x:x['due'])
    for it in its:it['pen']=cash(it.get('pen',0)+daccr(r,it,on));it['pdate']=str(on)
    for field in ('pen','amt'):
        for it in its:
            x=min(amt,it[field]);it[field]=cash(it[field]-x);amt=cash(amt-x)
            if x and field=='amt' and allocation is not None:
                allocation.append({**it['period'],'paid':x} if it.get('period') else {'paid':x})
    r['dl']=[it for it in its if it['amt']>0.005 or it['pen']>0.005]
    return amt
def add_dl(r,amt,due,by,pe=0,period=None):
    r.setdefault('dl',[]).append({'id':nid(),'amt':cash(amt),'orig':cash(amt),'due':str(due),
                                 'pen_from':str(due+dt.timedelta(days=1)),
                                 'pen':cash(pe),'ts':now().isoformat(timespec='seconds'),'by':by,
                                 **({'period':period} if period else {})})
def ledger(r):
    state={'status':r.get('status'),'dl':r.get('dl') or [],'debt':r.get('debt',0)}
    if r.get('debt_pen'):state['debt_pen']=r['debt_pen']
    return json.loads(json.dumps(state))
def payment_undo(r,p,before):
    after=ledger(r)
    if before!=after:p['undo']={'before':before,'after':after}
def legacy_undo(rid,p,current):
    """Берём остатки долга до и после старой оплаты из журнала."""
    for old,new in db.execute('select old,new from log where id=? order by rowid desc',(rid,)):
        try:
            a=json.loads(old);b=json.loads(new)
            added=(b.get('pays') or [])[len(a.get('pays') or []):]
            if (p in added and sum(x.get('kind') in ('part','debt') for x in added)==1
                    and ledger(b)==current):
                return {'before':ledger(a),'after':ledger(b)}
        except (TypeError,ValueError,AttributeError):pass
    return None

def apply_money(r,kind_,amt,method,by,qr=None,on=None,ts=None,term=None,n=1):
    """Зачисляет оплату по сроку или долгу и возвращает незачтённый остаток."""
    on=on or today()
    before=ledger(r)
    if kind_=='period':
        q=term_quote(r,n,term,on)
        check_contract_quote(r,q)
        if amt<q['amt']:
            if n!=1:raise Bad('Для частичного платежа выберите один срок.')
            paid_pen=min(amt,q['pen'])
            p=addpay(r,1,amt,paid_pen,method,by,qr,ts=ts,kind='part',term=term,discount_info=q,on=on)
            due=D(q['partial_due'])
            period={key:value for key,value in p['periods'][0].items() if key!='paid'}
            add_dl(r,q['rent_amt']-(amt-paid_pen),due,by,q['pen']-paid_pen,period)
            payment_undo(r,p,before)
            return 0
        addpay(r,n,q['amt'],q['pen'],method,by,qr,ts=ts,term=term,discount_info=q,on=on)
        amt=cash(amt-q['amt'])
        if amt<=0:return 0
    before_pen=dstate(r,on)['dpen']
    allocation=[]
    left=pay_dl(r,amt,on,allocation)
    if amt>left:
        paid_pen=cash(before_pen-dstate(r,on)['dpen'])
        p=addpay(r,0,cash(amt-left),paid_pen,method,by,qr,ts=ts,kind='debt')
        if allocation:p['periods']=allocation
        payment_undo(r,p,before)
    return left
def pay_closed_debt(r,amt,method,by,qr=None,ts=None):
    before=ledger(r)
    paid_pen=min(amt,r.get('debt_pen',0))
    payment=addpay(r,0,amt,paid_pen,method,by,qr,ts=ts,kind='debt')
    r['debt']=cash(r['debt']-amt)
    remaining_pen=cash(r.get('debt_pen',0)-paid_pen)
    if remaining_pen:r['debt_pen']=remaining_pen
    else:r.pop('debt_pen',None)
    payment_undo(r,payment,before)

def pending_discount(r):
    return (doc(r.get('client')) or {}).get('discount') or {}
def discounted(r,q):
    offer=pending_discount(r);gross=cash(q['amt']);rent=cash(gross-q['pen'])
    amount=cash(min(offer.get('amt',0),max(0,rent)))
    return {**q,'amt':cash(gross-amount),'rent_amt':cash(rent-amount),'before_discount':gross,
            'discount':amount,'discount_id':offer.get('id') if amount else None}
def discount_matches(r,q):
    offer=pending_discount(r)
    return q.get('discount_id')==(offer.get('id') if offer else None)
def quote(r,n,on=None,use_discount=True):
    o=owed(r,on or today(),n);q={'amt':sum(x['price']+x['pen'] for x in o),'pen':sum(x['pen'] for x in o),'items':o}
    return discounted(r,q) if use_discount else q
def term_quote(r,n,term=None,on=None):
    on=on or today()
    if term:
        k=paidn(r)+1
        initial=r.get('initial') if k==1 else None
        if not isinstance(term,str) or term not in TERM_DAYS:raise Bad('Неверный срок оплаты')
        if initial and term!=initial['term']:raise Bad('Сначала оплатите первый срок аренды')
        if not initial and term not in (r.get('rates') or {}):
            raise Bad('Цена на этот срок не настроена')
        start=pstart(r,k)
        days=TERM_DAYS[term]
        # Начисленная неустойка относится только к дням, которые закрывает платёж.
        # График и база неустойки остаются условиями действующей аренды.
        end=start+dt.timedelta(days=days)
        pe=carry=0
        for x in owed(r,on,(days+6)//7):
            duration=TERM_DAYS[x['type']]
            covered=min(duration,(end-D(x['start'])).days)
            if covered<=0:break
            allocated=cash(Decimal(str(x['pen']))*covered/duration)
            pe+=allocated
            carry=cash(x['pen']-allocated)
        rent_amt=plan(r,k)[1] if initial or term==recurring_plan(r,k)[0] else r['rates'][term]
        periods=[(start,days,rent_amt)]
    else:
        q=quote(r,n,on,use_discount=False)
        start=D(q['items'][0]['start'])
        last=q['items'][-1]
        end=D(last['start'])+dt.timedelta(days=TERM_DAYS[last['type']])
        days=(end-start).days
        pe=q['pen']
        rent_amt=q['amt']-pe
        carry=0
        periods=[(D(x['start']),TERM_DAYS[x['type']],x['price']) for x in q['items']]
    q=discounted(r,{'amt':cash(rent_amt+pe),'pen':cash(pe),'from':str(start),'to':str(end-dt.timedelta(days=1))})
    discount=q['discount']
    q['periods']=[]
    for first,length,price in periods:
        reduction=min(discount,price)
        discount=cash(discount-reduction)
        q['periods'].append({'from':str(first),'to':str(first+dt.timedelta(days=length-1)),
                             'price':cash(price-reduction)})
    q['carry_pen']=carry
    q['weekly']=cash(Decimal(str(q['rent_amt']))*7/days)
    q['partial_due']=str(partial_debt_due(due_of(r,paidn(r)+1,start),on))
    return q
def quote_stamp(q):
    return {key:q.get(key) for key in ('amt','pen','from','to','discount','discount_id')}
def check_amount(b,amount,q=None):
    if b.get('expected') is not None and num(b['expected'],0,10**12)!=cash(amount):
        raise Bad('Сумма изменилась. Откройте оплату заново.')
    if b.get('expected_quote') is not None and (q is None or b['expected_quote']!=quote_stamp(q)):
        raise Bad('Условия оплаты изменились. Откройте оплату заново.')
def bill_current(r,b,on=None):
    on=on or today()
    if b['kind']=='debt':return 0<b['amt']<=dstate(r,on)['dl']
    current=term_quote(r,1,on=on)
    return (within_contract(r,D(current['to'])) and b['amt']<=current['amt'] and b.get('base',paidn(r))==paidn(r) and discount_matches(r,b)
            and (not b.get('quote') or b['quote']==quote_stamp(current)))
def payment_quote(r,n,term=None,debt=False,on=None):
    on=on or today()
    q=term_quote(r,1 if term else n,term,on)
    check_contract_quote(r,q)
    q['dl']=dstate(r,on)['dl'] if debt else 0
    q['amt']=cash(q['amt']+q['dl'])
    q['stamp']=quote_stamp(q)
    return q
def sbp_fees(amt):
    c=cfg()
    return {key:percent(amt,c[key]) for key in ('tax','acq','receipt')}
def addpay(r,n,amt,pe,method,by,qr=None,ts=None,kind=None,term=None,discount_info=None,on=None):
    p={'ts':ts or now().isoformat(timespec='seconds'),'n':n,'amt':amt,'pen':pe,'method':method,'by':by}
    if n:
        k=paidn(r)+1
        p['due']=str(due_of(r,k,pstart(r,k)))
        if not term:
            types={plan(r,j)[0] for j in range(k,k+n)}
            if len(types)==1:p['period_type']=next(iter(types))
        info=discount_info if discount_info is not None else term_quote(r,n,term,on)
        if info.get('discount'):
            ci,c=get('client',r['client']);old=json.loads(json.dumps(c))
            if not discount_matches(r,info):raise Bad('Скидка изменилась. Откройте оплату заново.')
            p.update(discount=info['discount'],discount_id=info['discount_id'],discount_offer=c.get('discount'))
            c.pop('discount',None);put(ci,'client',c,'discount-used',by,old)
        principal=cash(amt-pe)
        p['periods']=[]
        for period in info['periods']:
            paid=min(principal,period['price'])
            principal=cash(principal-paid)
            p['periods'].append({**period,'paid':paid})
        if info['carry_pen']:
            before=ledger(r)
            add_dl(r,0,on or today(),by,info['carry_pen'])
            payment_undo(r,p,before)
    if qr:p['qr']=qr
    if kind:p['kind']=kind
    if term:p['term']=term
    if method=='qr':p['fees']=sbp_fees(amt)
    elif method in ('cash','transfer'):
        c=cfg()
        p['fees']={'tax':percent(amt,c[method+'_tax']),'acq':0,'receipt':percent(amt,c[method+'_receipt'])}
    r.setdefault('pays',[]).append(p)
    return p
def refunds(r):
    return r.get('refunds') or ([r['refund']] if r.get('refund') else [])

def refund_balance(r):
    return max(0,cash(r.get('refund_due',0)-sum(x['amt'] for x in refunds(r))))

def return_day(r,value,on):
    date=day(value or on)
    if not D(r.get('issued') or r['start'])<=date<=on:
        raise Bad('Укажите фактическую дату возврата от выдачи до сегодня.')
    return date

def return_settlement(r,returned):
    """Пропорциональный расчёт по сохранённым срокам и фактически внесённой плате."""
    served=min(returned,D(r['waiting'])) if r.get('waiting') else returned
    pause=pending_rental_pause(r,served)
    if pause:served=min(served,D(pause['from'])-dt.timedelta(days=1))
    periods={}
    k=r.get('base',0)+1
    manual=bool(r.get('base') or r.get('imported'))
    for p in r.get('pays') or []:
        n=p.get('n',0)
        principal=cash(p['amt']-p.get('pen',0))
        lines=p.get('periods')
        if lines is None:
            lines=[]
            if n>0 and p.get('kind')!='part':
                if n>1:manual=True
                else:
                    term=p.get('term') or p.get('period_type') or plan(r,k)[0]
                    start=D(p['due'])+dt.timedelta(days=1) if k>1 and p.get('due') else pstart(r,k)
                    end=start+dt.timedelta(days=TERM_DAYS[term]-1)
                    lines=[{'from':str(start),'to':str(end),'price':principal,'paid':principal}]
            if principal and not lines:manual=True
        k+=n
        for item in lines:
            if not item.get('from'):
                manual=True
                continue
            key=(D(item['from']),D(item['to']))
            entry=periods.setdefault(key,{'price':item['price'],'paid':0})
            entry['paid']=cash(entry['paid']+item['paid'])
    for p in owed(r,served):
        if D(p['start'])>served or not within_contract(r,D(p['start'])+dt.timedelta(days=TERM_DAYS[p['type']]-1)):break
        start=D(p['start'])
        end=start+dt.timedelta(days=TERM_DAYS[p['type']]-1)
        periods.setdefault((start,end),{'price':p['price'],'paid':0})
    rent_due=refund=0
    previous_end=None
    for (start,end),entry in sorted(periods.items()):
        if previous_end is not None and start<=previous_end:manual=True
        previous_end=max(end,previous_end or end)
        days=(end-start).days+1
        occupied_through=returned
        for window in reversed(r.get('rental_pauses') or []):
            left=D(window.get('effective_from') or window['from'])
            remaining=window.get('prepaid_days',0)
            if remaining and left<=end<left+dt.timedelta(days=remaining) and occupied_through>=left:
                right=D(window['resume']) if window.get('resume') else None
                occupied_through=(occupied_through-(right-left) if right and occupied_through>=right else left-dt.timedelta(days=1))
        used=max(0,(min(end,occupied_through)-start).days+1)
        unused=cash(Decimal(str(entry['price']))*(days-used)/days)
        charge=cash(entry['price']-unused)
        rent_due+=max(0,cash(charge-entry['paid']))
        refund+=max(0,cash(entry['paid']-charge))
    st=rstate({**r,'waiting':str(served)},returned)
    penalties=cash(st['pen']+st['dpen'])
    max_refund=None if r.get('base') or r.get('imported') else cash(sum(p['amt']-p.get('pen',0) for p in r.get('pays') or []))
    return {'refund':cash(refund),'debt':cash(rent_due+penalties),'penalty':penalties,
            'max_refund':max_refund,'manual':manual}

def active_of(field,val):
    for i,r in kind('rent'):
        if r.get('status')=='active' and r.get(field)==val:return i,r
def receipt_forecast(on=None):
    """Поступления по базовому графику активных аренд, без будущей неустойки и новых выдач."""
    on=on or today()
    week_end=on+dt.timedelta(days=6)
    month_end=on.replace(day=monthrange(on.year,on.month)[1])
    end=max(week_end,month_end)
    rows=[];overdue=0;closed_debt=0;skipped=0
    for rid,r in kind('rent'):
        if r.get('status')!='active':
            closed_debt+=r.get('debt',0);continue
        if r.get('waiting'):continue
        pause=pending_rental_pause(r,on)
        if pause and not pause.get('resume'):continue
        client_name=(doc(r.get('client')) or {}).get('name') or 'Удалённый клиент'
        bike=doc(r.get('bike')) or {};bike_name=' · '.join(x for x in (bike.get('num'),bike.get('name')) if x)
        rent_rows=[];rent_overdue=0
        def append(date,amount,category):
            if amount>0:rent_rows.append({'rent':rid,'client':client_name,'bike':bike_name,'date':str(date),'amt':cash(amount),'kind':category})
        try:
            k=paidn(r)+1;start=pstart(r,k);discount=pending_discount(r).get('amt',0)
            past=[x for x in owed(r,on) if day(x['pay'])<on]
            if past:
                rent_overdue+=sum(x['price']+x['pen'] for x in past)-min(discount,past[0]['price'])
                discount=0
            planned=(r.get('return_request') or {}).get('date')
            planned=day(planned) if planned else None
            while True:
                term,price=plan(r,k);due=due_of(r,k,start)
                if due>end or (planned and start>planned) or not within_contract(r,start+dt.timedelta(days=TERM_DAYS[term]-1)):break
                applied=min(discount,price);discount=0;amount=cash(price-applied)
                if due>=on:append(due,amount,'rent')
                start+=dt.timedelta(days=TERM_DAYS[term]);k+=1
            for debt in r.get('dl') or []:
                due=day(debt['due']);amount=debt['amt']+debt.get('pen',0)
                if due<on:rent_overdue+=amount+daccr(r,debt,on)
                elif due<=end:append(due,amount,'debt')
            overdue+=rent_overdue
            rows.extend(rent_rows)
        except (Bad,KeyError,ValueError,TypeError,OverflowError):skipped+=1
    rows.sort(key=lambda x:(x['date'],x['client'],x['rent']))
    week_to,month_to=str(week_end),str(month_end)
    return {'from':str(on),'week_to':week_to,'month_to':month_to,'rows':rows,
            'total7':cash(sum(x['amt'] for x in rows if x['date']<=week_to)),
            'total_month':cash(sum(x['amt'] for x in rows if x['date']<=month_to)),
            'overdue':cash(overdue),'closed_debt':cash(closed_debt),'skipped':skipped}
# ---------- Интернет-эквайринг Точки ----------
POLL=threading.Lock()
CLIENT_PAYMENT_CHECKS={}
# Интернет-эквайринг Точки: JWT, customerCode и при необходимости merchantId.
def tq():
    t=cfg().get('tochka') or {}
    if MOCK:return {'mock':1,**t}
    return t if t.get('jwt') and t.get('customer') and t.get('modes') else None
def tochka(method,path,body=None):
    with L:t=tq()
    if not t:raise Bad('Оплата по QR не подключена')
    return tochka_request(t['jwt'],method,path,body)
def tochka_request(jwt,method,path,body=None):
    rq=urllib.request.Request(TQB+path,json.dumps(body).encode() if body is not None else None,
        {'Authorization':'Bearer '+jwt,'Accept':'application/json','Content-Type':'application/json'},method=method)
    context=ssl.create_default_context()
    bank_ca=Path('/app/tochka-ca.pem')
    if urllib.parse.urlsplit(rq.full_url).hostname=='enter.tochka.com' and bank_ca.is_file():
        context.load_verify_locations(cafile=str(bank_ca))
    with urllib.request.urlopen(rq,timeout=25,context=context) as response:
        return json.load(response)
def tochka_customers():
    with L:
        jwt=(cfg().get('tochka') or {}).get('jwt')
    if not jwt:raise Bad('Сначала сохраните JWT.')
    try:
        data=tochka_request(jwt,'GET','/open-banking/v1.0/customers')['Data']
        rows=next(value for key,value in data.items()
                  if key.lower() in ('customer','customers') and isinstance(value,list))
    except urllib.error.HTTPError as e:
        if e.code==403:raise Bad('Точка запретила чтение кода клиента. Проверьте право ReadCustomerData или укажите customerCode вручную.') from None
        raise Bad(f'Точка вернула HTTP {e.code} при поиске кода клиента.') from None
    except (OSError,ValueError,KeyError,TypeError,StopIteration,AttributeError):
        raise Bad('Не удалось получить код клиента от Точки.') from None
    return list(dict.fromkeys(x['customerCode'] for x in rows if isinstance(x,dict)
                              and x.get('customerType')=='Business'
                              and re.fullmatch(r'[A-Za-z0-9]{1,9}',str(x.get('customerCode') or ''))))
def log_tochka_payment_424(error,path,link_id):
    details={'method':'POST','path':path,'paymentLinkId':link_id}
    for header in ('x-request-id','x-correlation-id'):
        value=error.headers.get(header,'') if error.headers else ''
        if re.fullmatch(r'[A-Za-z0-9-]{8,64}',value):
            details[header]=value
    try:
        body=json.loads(error.read(8192))
    except (OSError,ValueError):
        body={}
    finally:
        error.close()
    if isinstance(body,dict):
        errors=body.get('Errors',body.get('errors'))
        rows=[body]+(errors[:5] if isinstance(errors,list) else [])
        codes=[]
        for row in rows:
            if not isinstance(row,dict):continue
            for field in ('Code','code','ErrorCode','errorCode'):
                value=str(row.get(field,''))
                if re.fullmatch(r'(?:[A-Za-z][A-Za-z0-9_-]{0,63}|[0-9]{1,6})',value) and value not in codes:
                    codes.append(value)
        if codes:details['bankCodes']=codes
    print('tochka acquiring create HTTP 424',json.dumps(details,ensure_ascii=True),flush=True)

def qr_make(amt,purpose,receipt_email=None):
    t=tq()
    if not t:raise Bad('Заполните настройки интернет-эквайринга Точки.')
    if MOCK:return {'id':'mock'+nid(),'payload':'https://example.com/test-payment/'+nid(),'img':None}
    seconds=(dt.datetime.combine(today()+dt.timedelta(days=1),dt.time(),MSK)-now()).total_seconds()
    if seconds<60:raise Bad('День заканчивается. Создайте ссылку после 00:00 по Москве.')
    data={'customerCode':t['customer'],'amount':format(Decimal(str(amt)),'.2f'),
          'purpose':purpose[:140],'paymentMode':t['modes'],'preAuthorization':False,
          'ttl':int(seconds//60),'paymentLinkId':'rent-'+nid()}
    if t.get('retailer'):data['merchantId']=t['retailer']
    path='/acquiring/v1.0/payments'
    if receipt_email:
        path+='_with_receipt'
        data['Client']={'email':receipt_email}
        data['Items']=[{'name':'Оплата по договору аренды электровелосипеда',
                        'amount':data['amount'],'quantity':1}]
    try:
        operation=tochka('POST',path,{'Data':data})['Data']
        payload=chat_url(operation['paymentLink'])
        operation_id=operation['operationId']
        if not payload or not isinstance(operation_id,str) or not operation_id:raise ValueError('payment response')
        return {'id':operation_id,'payload':payload,'img':None}
    except urllib.error.HTTPError as e:
        if e.code==424:
            link_id=data['paymentLinkId']
            log_tochka_payment_424(e,path,link_id)
            what='ссылку на оплату с чеком' if receipt_email else 'ссылку на оплату'
            raise Bad(f'Точка не смогла создать {what}. Если ошибка повторится, сообщите в прокат код {link_id}.') from None
        print('tochka acquiring create HTTP',e.code)
        if e.code==403:raise Bad('Точка запретила создание ссылки. Проверьте право MakeAcquiringOperation у JWT.') from None
        raise Bad(f'Точка вернула HTTP {e.code} при создании ссылки.') from None
    except (OSError,KeyError,TypeError,ValueError):
        print('tochka acquiring create failed')
        raise Bad('Не удалось создать платёжную ссылку Точки.') from None

def acquiring_confirmation(q):
    path='/acquiring/v1.0/payments/'+urllib.parse.quote(q['tid'],safe='')
    operations=tochka('GET',path)['Data']['Operation']
    for op in operations:
        if op.get('operationId')!=q['tid']:continue
        if op.get('status')=='EXPIRED':return {'expired':True}
        if op.get('status')!='APPROVED':return None
        if Decimal(str(op['amount']))!=Decimal(str(q['amt'])):
            raise ValueError('confirmed payment amount differs')
        mode=op.get('paymentType')
        if mode not in ('card','sbp','digitalRuble'):
            raise ValueError('unrecognized confirmed payment type')
        stamp=dt.datetime.fromisoformat(op['paidAt']) if op.get('paidAt') else None
        if stamp is not None and stamp.tzinfo is None:raise ValueError('payment time lacks timezone')
        return {'transaction':txt(op.get('transactionId') or op.get('paymentId'),80),
                'bank_mode':mode,'paid_ts':stamp.astimezone(MSK) if stamp else None}
    return None

def period_qr_current(r,q,on):
    if (paidn(r)!=q['base'] or not discount_matches(r,q)):return False
    try:current=term_quote(r,q['n'],q.get('term'),on)
    except Bad:return False
    part=q.get('dpart',0)
    return (within_contract(r,D(current['to'])) and cash(current['amt']+part)==q['amt'] and current['pen']==q['pen']
            and (not q.get('quote') or q['quote']==quote_stamp(current))
            and (not q.get('start') or q['start']==current['from'])
            and (not part or part==dstate(r,on)['dl']))
def qr_available(r,q,on):
    if q.get('provider')!='acquiring' or q.get('status')!='open' or q['date']!=str(on) or not r or r.get('waiting'):return False
    active=r['status']=='active'
    if active and pending_rental_pause(r,on):return False
    if q.get('bill'):
        b=doc(q['bill'])
        return active and b and b['status']=='open' and b['amt']==q['amt'] and bill_current(r,b,on)
    if q['n']:return active and period_qr_current(r,q,on)
    if active:return q.get('dpart',0)>0 and q['amt']==dstate(r,on)['dl']
    return not q.get('dpart') and q['amt']==r.get('debt',0)
def new_qr(rid,r,n,by,debt=False,bill=None,term=None,expected=None,expected_quote=None,receipt_email=None):
    """QR: на выставленный платёж (bill); на n периодов (+ долг, если debt); на долг активной аренды (n=0); на долг закрытой аренды.
    Сумма фиксируется на сегодня, QR действует до конца дня."""
    pe=0;dp=0;on=today();q=None
    if bill:
        if not bill_current(r,bill[1],on):raise Bad('Условия платежа изменились. Выставьте платёж заново.')
        amt=bill[1]['amt']
    elif n:
        q=term_quote(r,n,term,on);check_contract_quote(r,q);amt=q['amt'];pe=q['pen']
        if debt:dp=dstate(r,on)['dl'];amt+=dp
    elif r.get('status')=='active':amt=dstate(r,on)['dl'];dp=amt
    else:amt=r.get('debt',0);pe=r.get('debt_pen',0)
    amt=cash(amt)
    check_amount({'expected':expected,'expected_quote':expected_quote},amt,{**q,'amt':amt} if q else None)
    if amt<=0:
        if n and not bill and q.get('discount'):
            old=json.loads(json.dumps(r));addpay(r,n,0,0,'discount',by,term=term,discount_info=q)
            void_bills(rid,by,period_only=True);put(rid,'rent',r,'pay',by,old);return None
        raise Bad('Нечего оплачивать')
    c=doc(r['client']) or {}
    receipt_key=None
    if by=='клиент':
        email=receipt_email if receipt_email is not None else c.get('receipt_email','')
        email=email.strip() if isinstance(email,str) else ''
        if len(email)>254 or not re.fullmatch(r'[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+',email):
            raise Bad('Укажите действующую почту для чека.')
        receipt_email=email
        receipt_key=hmac.new(TOK.encode(),email.encode(),hashlib.sha256).hexdigest()
        if c.get('receipt_email')!=email:
            c['receipt_email']=email
            save(r['client'],'client',c)
    modes=sorted((tq() or {}).get('modes') or [])
    for qid,existing in kind('qr'):
        if (existing.get('payment_modes')==modes
                and existing.get('receipt_key')==receipt_key
                and existing['rent']==rid and existing.get('bill')==(bill[0] if bill else None)
                and existing['n']==n and existing.get('term')==term and existing.get('dpart',0)==dp
                and existing['amt']==amt and qr_available(r,existing,on)):
            return qid
    m=qr_make(amt,('Аренда электровелосипеда'+(f", договор {r['contract']}" if r.get('contract') else '')+f", {c.get('name','')}").strip(', '),receipt_email)
    d={'provider':'acquiring','receipt_key':receipt_key,'payment_modes':modes,'rent':rid,'n':n,'amt':amt,'pen':pe,'dpart':dp,'base':paidn(r),'date':str(on),'status':'open','tid':m['id'],'payload':m['payload'],'img':m['img'],'ts':now().isoformat(timespec='seconds')}
    if bill:
        d['bill']=bill[0]
        if bill[1]['kind']=='period':d['quote']=quote_stamp(term_quote(r,1,on=on))
    if term:d.update(term=term,start=q['from'])
    if n and not bill:d.update({key:q.get(key) for key in ('discount','discount_id')});d['quote']=quote_stamp(q)
    qid=nid();put(qid,'qr',d,'qr',by);return qid
def on_paid(qid,q,transaction='',paid_date=None,bank_mode=None,paid_ts=None):
    """Банк подтвердил оплату QR. Засчитываем автоматически, если это ещё имеет смысл; иначе — в «Не распознано»."""
    q=doc(qid)
    if not q or q.get('status') not in ('open','void'):return
    cancelled=q.get('status')=='void'
    old=dict(q)
    r=doc(q['rent']);ok=False;o=json.loads(json.dumps(r)) if r else None;t=today()
    confirmed=now().isoformat(timespec='seconds')
    payment_day=paid_ts.date() if paid_ts else t
    same_day=q['date']==str(t)==str(payment_day)
    if paid_ts is not None:
        recorded=paid_ts.isoformat(timespec='seconds')
    elif paid_date is not None:
        recorded=dt.datetime.combine(paid_date,dt.time(),MSK).isoformat(timespec='seconds')
    else:
        recorded=confirmed
    needs_date=paid_ts is None and paid_date is None and not same_day
    act_=r and r.get('status')=='active' and not r.get('waiting') and not pending_rental_pause(r,t) and not cancelled and paid_date is None and same_day
    if act_ and q.get('bill'):
        b=doc(q['bill'])
        same_quote=not q.get('quote') or q['quote']==quote_stamp(term_quote(r,1))
        if b and b.get('status')=='open' and b['amt']==q['amt'] and bill_current(r,b) and same_quote and q['date']==str(t):
            apply_money(r,b['kind'],q['amt'],'qr','Точка',qr=qid,on=t,ts=recorded)
            r['pays'][-1]['bill']=q['bill']
            ob=dict(b);b['status']='paid';b['paid']=now().isoformat(timespec='seconds');put(q['bill'],'bill',b,'bill-paid','',ob);ok=True
    elif act_ and q['n'] and str(t)==q['date'] and period_qr_current(r,q,t):
        dp=q.get('dpart',0)
        if dp:apply_money(r,'debt',dp,'qr','Точка',qr=qid,on=t,ts=recorded)
        terms=term_quote(r,q['n'],q.get('term'),on=t)
        addpay(r,q['n'],cash(q['amt']-dp),q['pen'],'qr','Точка',qid,ts=recorded,term=q.get('term'),discount_info=terms,on=t)
        ok=True
    elif act_ and not q.get('bill') and not q['n'] and q.get('dpart') and r.get('dl') and q['date']==str(t):
        apply_money(r,'debt',cash(q['amt']),'qr','Точка',qr=qid,on=t,ts=recorded);ok=True
    elif r and not cancelled and same_day and paid_date is None and not q.get('bill') and not q.get('dpart') and not q['n'] and r.get('status')!='active' and cash(r.get('debt',0))==q['amt']:
        pay_closed_debt(r,q['amt'],'qr','Точка',qid,ts=recorded);ok=True
    def bank_fees(amount):
        fees=sbp_fees(amount)
        if bank_mode=='card':fees['acq']=percent(amount,cfg().get('card_acq',0))
        return fees
    credited=0
    if ok:
        # Один банковский платёж может содержать аренду и доплату. Округляем удержания по всей операции.
        for payment in (r.get('pays') or [])[len(o.get('pays') or []):]:
            if bank_mode:payment['bank_mode']=bank_mode
            previous=bank_fees(credited)
            credited=cash(credited+payment['amt'])
            payment['fees']={key:cash(fee-previous[key]) for key,fee in bank_fees(credited).items()}
        if paidn(r)>paidn(o):
            void_bills(q['rent'],'Точка',period_only=True);close_requests(q['rent'],'Точка')
        put(q['rent'],'rent',r,'pay-qr','',o)
    uncredited=cash(q['amt']-credited)
    q.update(status='paid',result='applied' if ok and uncredited==0 else 'review',confirmed=confirmed)
    if not needs_date:q['paid_on']=recorded[:10]
    if transaction:q['transaction']=transaction
    if bank_mode:q['bank_mode']=bank_mode
    put(qid,'qr',q,'qr-paid','',old)
    c=(doc((r or {}).get('client','')) or {}).get('name','')
    if ok and uncredited<=0:say(f"Оплата по QR: {c}, {rub(q['amt'])}.")
    else:
        booked_fees=bank_fees(credited)
        fees={key:cash(fee-booked_fees[key]) for key,fee in bank_fees(q['amt']).items()}
        put(nid(),'unk',{'ts':recorded,'needs_date':needs_date,'bank_mode':bank_mode,'amt':uncredited,'qr':qid,'rent':q['rent'],'status':'open','fees':fees,
            'why':'Переплата сверх долга' if ok else 'Оплата по отменённому QR' if cancelled else 'Оплата пришла после изменений в аренде или не в тот день'},'unk','')
        say(f"Платёж по QR не распознан: {c}, {rub(uncredited)}. Разберите в приложении.")
def poll(payment_id=None):
    if MOCK or not POLL.acquire(blocking=False):return
    try:
        with L:
            if not tq():return
            cutoff=today()-dt.timedelta(days=QR_RECONCILE_DAYS)
            pending=[(i,q) for i,q in kind('qr') if q.get('provider')=='acquiring'
                     and (payment_id is None or i==payment_id)
                     and q['status'] in ('open','void') and not q.get('checked') and D(q['date'])>=cutoff]
        for i,q in pending:
            try:
                result=acquiring_confirmation(q)
                if not result:continue
                with L,db:
                    current=doc(i)
                    if not current or current['tid']!=q['tid'] or current['status'] not in ('open','void'):continue
                    if result.get('expired'):
                        put(i,'qr',{**current,'status':'void','checked':str(today())},'payment-expired','',current)
                    else:on_paid(i,current,**result)
            except (urllib.error.HTTPError, OSError, KeyError, TypeError, ValueError, InvalidOperation) as error:
                print('tochka acquiring status',getattr(error,'code',type(error).__name__))
    finally:POLL.release()
# ---------- права и представление ----------
def qr_needs_statement(q,on):
    cutoff=on-dt.timedelta(days=QR_RECONCILE_DAYS)
    return q['status'] in ('open','void') and not q.get('checked') and (q.get('provider')!='acquiring' or D(q['date'])<cutoff)

def statement_date(value,q,on):
    date=day(value)
    if date>on or (q and date<D(q['date'])):
        raise Bad('Дата поступления должна быть между датой создания QR и сегодняшним днём.')
    return date

def adm_of(u):
    for i,d in kind('admin'):
        if d.get('tg')==u:return i,d
def role(u):
    if u==OWNER:return 'owner',None
    a=adm_of(u)
    if a:return ('off',a) if a[1].get('disabled') else ('admin',a)
    b=db.execute('select client from bind where tg=?',(u,)).fetchone()
    client=doc(b[0]) if b else None
    if client and not client.get('arch') and not client.get('purged'):return 'client',b[0]
    return 'new',None
def snapshot(ro,P):
    """Все данные для главного аккаунта или администратора; аренды и велосипеды с готовыми расчётами."""
    fin=ro=='owner' or 'reports' in P
    payment_history=fin or bool({'pay_accept','partial','bill','pay_review','pay_delete'}.intersection(P))
    out={k:{} for k in KINDS if k!='cfg'};t=today()
    busy={r['bike']:i for i,r in kind('rent') if r.get('status')=='active'}
    for i,k,d in db.execute('select id,kind,data from docs'):
        if k=='cfg':continue
        d=json.loads(d)
        if k=='admin':
            if ro!='owner':continue
            d['perms']=admin_permissions(d.get('perms') or [])
        if k=='exp' and not(fin or 'exp' in P):continue
        if k=='rent':
            d['st']=rstate(d,t)
            if d.get('status')=='active' and not d.get('waiting') and (ro=='owner' or 'rent_pause' in P):
                next_period=paidn(d)+1
                pause=next_rental_pause(d,next_period)
                if d['st']['pause'] or (next_period>1 and not d['st']['dl']):
                    first,last=rental_pause_start_range(d,next_period,pause,t)
                    if first<=last:
                        d['pause_dates']={'min':str(first),'max':str(last),'issued':d.get('issued') or d['start']}
                        if pause and not d['st']['pause']:
                            d['pause_dates']['ended']=pause
            if fin:d['renewed']=renewed_after_first_term(d,t)
            if ro=='owner' or 'rent_return' in P:d['refund_remaining']=refund_balance(d)
            if not payment_history:
                for hidden in ('pays','dl','refund','refunds','refund_due','waived'):
                    d.pop(hidden,None)
        if k=='bill' and not (payment_history or 'pay_qr' in P):continue
        if k=='bill' and d.get('status')=='open':
            rent=doc(d['rent'])
            d['stale']=not (rent and rent.get('status')=='active' and not rent.get('waiting') and not pending_rental_pause(rent,t) and bill_current(rent,d,t))
        if k=='req' and d.get('status')=='pending':
            rent=doc(d['rent'])
            if not rent or rent.get('status')!='active' or rent.get('waiting'):continue
        if k=='unk' and ro!='owner' and not {'reports','pay_review'}.intersection(P):continue
        if k=='bike':
            d['rent']=busy.get(i)
            if not fin:d.pop('cost',None);d.pop('sale',None)
        if k=='qr':
            if ro!='owner' and not {'pay_qr','pay_review'}.intersection(P):continue
            d.pop('img',None)
            if ro!='owner' and 'pay_qr' not in P:d.pop('payload',None);d.pop('tid',None)
        if k=='unk' and d['status']=='open' and 'needs_date' not in d:
            linked=doc(d.get('qr'))
            d['needs_date']=bool(linked and d['ts'][:10]!=linked['date'])
        out[k][i]=d
    c=cfg();tc=c.pop('tochka',{}) or {}
    if ro=='owner':c['bot_info']=bot_info_data(c)
    else:c.pop('bot_info',None)
    c.update(contact_data(c))
    c['tochka']={'on':bool(tq()),'retailer':tc.get('retailer',''),'customer':tc.get('customer',''),'modes':tc.get('modes',['card','sbp']),'jwt':bool(tc.get('jwt')),'hook':tc.get('hook','')} if ro=='owner' else {'on':bool(tq())}
    if ro!='owner':c.pop('pen_rates',None)
    c['pen_active']=charge_rate_on(t)
    if not fin:c={x:c[x] for x in('week','month','renewal_rates','pen','pen_active','grace','cdef','archdays','cats','tochka')}
    result={'docs':out,'cfg':c,'today':str(t)}
    if fin:result['forecast']=receipt_forecast(t)
    if ro=='owner':
        reminder=backup_status()
        result['bank_reconcile']=[
            {'id':i,'date':q['date'],'amt':q['amt'],'rent':q['rent'],'bank_qr':q['tid']}
            for i,q in kind('qr') if qr_needs_statement(q,t)
        ]
        result.update(backup={'ts':reminder['last']} if reminder['last'] else None,backup_reminder=reminder)
    return result
def client_payment_view(qid,q,r):
    status=q['status']
    if status=='paid':
        if q.get('result')=='review':
            status='review'
        elif q.get('result')=='reviewed':
            status='reviewed'
    elif status=='open' and not qr_available(r,q,today()):
        status='void'
    quote=q.get('quote') or {}
    paid_until=None
    if status=='paid' and r.get('status')=='active' and any(
            p.get('qr')==qid and p.get('n') and p.get('kind')!='part' for p in r.get('pays') or []):
        paid_until=rstate(r)['until']
    return {'id':qid,'status':status,'amt':q['amt'],'term':q.get('term'),'n':q['n'],
            'from':quote.get('from'),'to':quote.get('to'),'until':paid_until}

def mine(cid):
    c=doc(cid) or {};a=active_of('client',cid);cf=cfg();t=today()
    r=None
    if a:
        i,d=a;st=rstate(d,t)
        q1={'amt':0} if st['pause'] else quote(d,1,t)
        qr=next(({'id':j,'amt':x['amt'],'n':x['n'],'payload':x['payload'],'img':x.get('img')}
                 for j,x in kind('qr') if x.get('rent')==i and qr_available(d,x,t)),None)
        bills=[{'id':j,'amt':x['amt'],'kind':x['kind'],'ts':x['ts'],
                'partial_due':str(partial_debt_due(D(st['next']),t)) if x['kind']=='period' and x['amt']<q1['amt'] else None}
               for j,x in kind('bill') if x.get('rent')==i and x.get('status')=='open' and not d.get('waiting') and not st['pause'] and bill_current(d,x,t)]
        bike=doc(d['bike']) or {}
        r={'id':i,'issued':d.get('issued'),'type':d['type'],'st':st,'bike':{key:bike.get(key) for key in ('num','name')},'q1':q1['amt'],'bills':bills,
           'waiting':d.get('waiting'),'terms':list(d.get('rates') or {}),'return_request':d.get('return_request'),
           'pays':[{**{k:p.get(k) for k in ('ts','n','amt','pen','method','kind','term','discount','bank_mode')},
                    'periods':[{k:item[k] for k in ('from','to')} for item in p.get('periods') or [] if item.get('from') and item.get('to')]}
                   for p in (d.get('pays') or [])[-30:]],'qr':None if d.get('waiting') else qr}
    closed=[d for _,d in kind('rent') if d.get('client')==cid and d.get('status')!='active']
    payment_rents={a[0]:a[1]} if a else {i:d for i,d in kind('rent') if d.get('client')==cid}
    latest=max(((i,q) for i,q in reversed(kind('qr')) if q.get('receipt_key') and q['rent'] in payment_rents),
               key=lambda item:item[1].get('ts') or item[1]['date'],default=None)
    payment=client_payment_view(*latest,payment_rents[latest[1]['rent']]) if latest else None
    debt=cash(sum(d.get('debt',0) for d in closed))
    refund_due=cash(sum(refund_balance(d) for d in closed))
    info=bot_info_data(cf)
    short_name='ИП Старчевский М.Ю.' if info['name']==BOT_INFO_DEFAULTS['name'] else info['name']
    operator={'name':short_name,'inn':info['inn'],'ogrnip':info['ogrnip'],'city':BOT_INFO_CITY}
    return {'role':'client','today':str(t),'name':c.get('name',''),'receipt_email':c.get('receipt_email',''),'discount':({'amt':c['discount']['amt']} if c.get('discount') else None),'rent':r,'payment':payment,'debt':debt,'refund_due':refund_due,'cdef':cf['cdef'],'pen':charge_rate_on(t),'grace':cf['grace'],'qr':bool(tq()),'fio':c.get('name',''),'operator':operator,**contact_data(cf)}
# ---------- действия ----------
NEED={'issue':'rent_issue','return':'rent_return','return_quote':'rent_return','refund_paid':'rent_return','waitreturn':'rent_return','rates':'rent_rates','rentnote':'rent_note',
      'rent_swap':'rent_swap','rent_pause':'rent_pause','rent_resume':'rent_pause','rent_cancel_pause':'rent_pause',
      'price':'rent_rates','contract':'rent_contract','fix':'rent_date','seize':'seize','returnack':'rent_return',
      'pay':'pay_accept','paydebt':'pay_accept','paydl':'pay_accept','billpaid':'pay_accept','paypart':'partial',
      'bill':'bill','billvoid':'bill','qr':'pay_qr','qrcancel':'pay_qr','unk':'pay_review','paydel':'pay_delete',
      'defer':'defer_manual','undefer':'defer_manual','req':'defer_requests','nopen':'pen_toggle','waive':'pen_waive',
      'client':'client_edit','black':'client_block','archive':'client_archive','unarchive':'client_archive',
      'bike':'bike_edit','bikestat':'bike_status','exp':'exp','expdel':'exp'}
QUOTE_PERMS={'pay_accept','partial','pay_qr','bill'}
OWNERONLY={'cfg','admin','admindel','purge','discount','bankcheck'}
def archive(i,d,why,by,o):
    """Клиент уходит в архив: скрыт из списков и выдачи, вход и ссылки сброшены. Аренды и платежи остаются."""
    d['arch']=str(today());d['archwhy']=why;put(i,'client',d,'archive',by,o)
    db.execute('delete from bind where client=?',(i,));db.execute('delete from inv where client=?',(i,))
    for j,x in kind('req'):
        if x.get('client')==i and x.get('status')=='pending':ox=dict(x);x['status']='no';put(j,'req',x,'req',by,ox)
def autoarch(t):
    """Ночью: клиенты без аренды дольше N дней (от возврата или от добавления) уходят в архив."""
    n=int(cfg().get('archdays',30))
    if n<=0:return
    rs=kind('rent')
    for i,c in kind('client'):
        if c.get('arch'):continue
        mine_=[r for _,r in rs if r.get('client')==i]
        if any(r.get('status')=='active' or r.get('debt',0)>0 or refund_balance(r)>0 for r in mine_):continue
        last=max([c.get('created') or '2000-01-01']+[r.get('closed') or r.get('issued') or '' for r in mine_])
        if D(last[:10])<=t-dt.timedelta(days=n):archive(i,c,'auto','',dict(c))
def need_v(b,d):
    if b.get('v') is not None and b.get('v')!=d.get('_v'):raise Bad('Данные только что изменились. Обновите экран.')
def get(k,i):
    r=ID.fullmatch(str(i or '')) and row(str(i))
    if not r or r[0]!=k:raise Bad('Запись не найдена')
    return str(i),r[1]
def void_bills(rid,by,period_only=False):
    for j,x in kind('bill'):
        if x.get('rent')==rid and x.get('status')=='open' and (not period_only or x['kind']=='period'):
            ox=dict(x);x['status']='void';put(j,'bill',x,'bill-void',by,ox)
def close_requests(rid,by):
    for j,x in kind('req'):
        if x.get('rent')==rid and x.get('status')=='pending':
            ox=dict(x);x['status']='no';put(j,'req',x,'req',by,ox)
def act(a,b,ro,P,by):
    """Выполняет действие главного аккаунта или администратора. Возвращает ответ (dict). Вызывать под замком."""
    if a in OWNERONLY and ro!='owner':raise PermissionError
    if ro=='admin' and a in NEED and NEED[a] not in P:raise PermissionError
    if a in ('defer','req'):raise Bad('Новые отсрочки отключены.')
    if ro=='admin' and a=='quote' and not QUOTE_PERMS.intersection(P):raise PermissionError
    if a not in NEED and a not in OWNERONLY and a!='quote':raise Bad('Неизвестное действие')
    if a=='discount':
        i,c=get('client',b.get('id'));need_v(b,c)
        if c.get('purged'):raise Bad('Клиент удалён')
        old=json.loads(json.dumps(c));amount=num(b.get('amt') or 0)
        if amount:c['discount']={'id':nid(),'amt':amount,'note':txt(b.get('note'),200),'ts':now().isoformat(timespec='seconds'),'by':by}
        else:c.pop('discount',None)
        put(i,'client',c,'discount',by,old)
        for rid,r in kind('rent'):
            if r.get('client')==i and r.get('status')=='active':
                for bid,bill in kind('bill'):
                    if bill.get('rent')==rid and bill.get('kind')=='period' and bill.get('status')=='open':
                        previous=dict(bill);bill['status']='void';put(bid,'bill',bill,'bill-void',by,previous)
        tell(i,f'Вам назначена скидка {rub(amount)} на следующую оплату аренды. Она появится при выборе срока в приложении.' if amount else 'Скидка на следующую оплату отменена.')
        return {}
    t=today()
    if a=='client':
        i=str(b.get('id') or nid());old=doc(i) if b.get('id') else None
        if b.get('id'):i,old=get('client',i);need_v(b,old)
        d=dict(old or {'created':str(t)})
        d.update(name=txt(b.get('name'),80),phone=txt(b.get('phone'),30),contract=txt(b.get('contract'),40),cdate=txt(b.get('cdate'),10),src=txt(b.get('src'),40),note=txt(b.get('note'),500))
        if not d['name']:raise Bad('Укажите ФИО')
        ph=digits(d['phone'])
        if ph and not b.get('force') and (not old or digits(old.get('phone'))!=ph):
            for j,x in kind('client'):
                if j!=i and not x.get('purged') and digits(x.get('phone'))==ph:raise Dup(j,x.get('name',''),bool(x.get('arch')))
        put(i,'client',d,'client',by,old);return {'id':i}
    if a=='archive':
        i,d=get('client',b.get('id'))
        if active_of('client',i):raise Bad('Сначала завершите аренду клиента')
        o=dict(d);archive(i,d,'manual',by,o);return {}
    if a=='unarchive':
        i,d=get('client',b.get('id'))
        if d.get('purged'):raise Bad('Клиент удалён навсегда')
        o=dict(d);d.pop('arch',None);d.pop('archwhy',None);d['created']=str(t);put(i,'client',d,'unarchive',by,o);return {}
    if a=='purge':
        i,d=get('client',b.get('id'))
        if b.get('confirm')!='УДАЛИТЬ':raise Bad('Нужно подтверждение')
        if not d.get('arch'):raise Bad('Сначала отправьте клиента в архив')
        if active_of('client',i):raise Bad('У клиента активная аренда')
        nd={'name':'Удалённый клиент','phone':'','purged':str(t),'arch':d.get('arch'),'archwhy':d.get('archwhy'),'created':d.get('created'),'_v':d.get('_v',0)+1}
        save(i,'client',nd);db.execute('delete from bind where client=?',(i,));db.execute('delete from inv where client=?',(i,))
        db.execute('update log set old=NULL,new=NULL where id=?',(i,))
        write_log('purge',by,i);return {}
    if a=='black':
        i,d=get('client',b.get('id'));o=dict(d);d['black']=bool(b.get('on'));d['bnote']=txt(b.get('note'),300);put(i,'client',d,'black',by,o);return {}
    if a=='bike':
        i=str(b.get('id') or nid());old=None
        if b.get('id'):i,old=get('bike',i);need_v(b,old)
        d=dict(old or {'status':'free','created':str(t)})
        d.update(num=txt(b.get('num'),20),name=txt(b.get('name'),80),vin=txt(b.get('vin'),40),note=txt(b.get('note'),500),point=txt(b.get('point'),60))
        if ro=='owner' or 'reports' in P:d.update(cost=num(b.get('cost') or 0),bought=txt(b.get('bought'),10))
        if d.get('bought'):
            bought=day(d['bought'])
            d['bought']=str(bought)
            if bought>t:raise Bad('Дата покупки не может быть в будущем')
            if d.get('gone') and bought>D(d['gone']):raise Bad('Дата покупки позже даты архива')
        if not d['name']:raise Bad('Укажите название')
        put(i,'bike',d,'bike',by,old);return {'id':i}
    if a=='bikestat':
        i,d=get('bike',b.get('id'));need_v(b,d);s=b.get('status');o=dict(d)
        if s not in('free','repair','sold','off'):raise Bad('Неверный статус')
        if active_of('bike',i):raise Bad('Велосипед сейчас в аренде')
        archive_day=day(b.get('date') or t)
        if s in('sold','off') and archive_day>t:raise Bad('Дата архива не может быть в будущем')
        if s in('sold','off') and d.get('bought') and archive_day<D(d['bought']):raise Bad('Дата архива раньше покупки')
        last=max([r.get('closed') or r.get('issued') or r.get('start') for _,r in kind('rent') if r.get('bike')==i]+['0001-01-01'])
        if s in('sold','off') and str(archive_day)<last:raise Bad('Дата архива раньше последней аренды велосипеда')
        if d.get('sale') and s!='sold' and b.get('cancel_sale') is not True:
            raise Bad('Подтвердите отмену продажи: она изменит отчёт и окупаемость.')
        d['status']=s;d.pop('sale',None);d.pop('gone',None)
        if s=='sold':d['sale']={'amt':num(b.get('amt')),'date':str(archive_day)}
        if s in('sold','off'):d['gone']=str(archive_day)
        put(i,'bike',d,'bikestat',by,o);return {}
    if a=='exp':
        i=str(b.get('id') or nid());old=None
        if b.get('id'):i,old=get('exp',i);need_v(b,old)
        bk=str(b.get('bike') or '')
        if bk:get('bike',bk)
        date=day(b.get('date'))
        if date>t:raise Bad('Расход учитывается по дате оплаты. Будущая дата недоступна.')
        d={'date':str(date),'amt':num(b.get('amt'),0.01),'cat':txt(b.get('cat'),40) or 'Прочее','bike':bk,'title':txt(b.get('title'),120)}
        put(i,'exp',d,'exp',by,old);return {'id':i}
    if a=='expdel':
        i,d=get('exp',b.get('id'));db.execute('delete from docs where id=?',(i,))
        write_log('expdel',by,i,old=d);return {}
    if a=='issue':
        ci,c=get('client',b.get('client'));bi,bk=get('bike',b.get('bike'))
        if c.get('arch'):raise Bad('Клиент в архиве. Сначала верните его из архива.')
        if active_of('client',ci):raise Bad('У клиента уже есть активная аренда')
        if active_of('bike',bi) or bk.get('status')!='free':raise Bad('Велосипед не свободен')
        term=b.get('term')
        if 'term' in b:
            if not isinstance(term,str) or term not in TERM_DAYS:raise Bad('Выберите первый срок аренды')
            rates=rate_prices(b.get('rates',cfg()['renewal_rates']))
            ty='m' if term=='m' else 'w'
            price=rates[ty]
            method=b.get('method')
            if method not in ('cash','transfer','no'):raise Bad('Выберите способ оплаты')
            n=int(method!='no')
        else:
            ty=b.get('type')
            if ty not in BASE_TERMS:raise Bad('Выберите неделю или месяц')
            price=num(b.get('price'),1)
            method='transfer' if b.get('method')=='transfer' else 'cash'
            n=integer(b.get('payn') or 0,0,24)
        iss=day(b.get('date') or t)
        if iss>t:raise Bad('Дата выдачи не может быть в будущем')
        if iss<t-dt.timedelta(days=60):raise Bad('Дата выдачи слишком давняя')
        if bk.get('bought') and iss<D(bk['bought']):raise Bad('Дата выдачи раньше покупки велосипеда')
        for _,previous in kind('rent'):
            if previous.get('bike')==bi or previous.get('client')==ci:
                if previous.get('closed') and iss<D(previous['closed']):
                    raise Bad('Дата выдачи пересекается с предыдущей арендой')
        r={'client':ci,'bike':bi,'type':ty,'price':price,'issued':str(iss),'free':bool(b.get('free')),
           'start':str(iss+dt.timedelta(days=1 if b.get('free') else 0)),'status':'active','pays':[],'by':by,'contract':txt(b.get('contract'),40)}
        r['contract_limit']=str(rental_anniversary(r))
        if term:r.update(rates=rates,initial={'term':term,'price':rates[term]})
        if b.get('first') not in (None,''):r['once']={'1':num(b.get('first'),1)}
        i=nid()
        if n:
            q=term_quote(r,n,term,iss)
            check_contract_quote(r,q)
            check_amount(b,q['amt'],q)
            addpay(r,n,q['amt'],q['pen'],method,by,term=term,discount_info=q,
                ts=None if iss==t else dt.datetime.combine(iss,now().time(),MSK).isoformat(timespec='seconds'))
        put(i,'rent',r,'issue',by);return {'id':i}
    if a=='quote':
        i,r=get('rent',b.get('id'));n=integer(b.get('n',1),1,24)
        if r.get('status')!='active' or r.get('waiting'):raise Bad('Нечего оплачивать')
        if pending_rental_pause(r,t):raise Bad('Оплата доступна после возобновления аренды.')
        return payment_quote(r,n,b.get('term'),bool(b.get('debt')),t)
    if a=='rent_swap':
        i,r=get('rent',b.get('id'));need_v(b,r)
        if r['status']!='active':raise Bad('Аренда уже закрыта.')
        bi,bike=get('bike',b.get('bike'))
        if bi==r['bike']:return {}
        if bike.get('status')!='free' or active_of('bike',bi):raise Bad('Велосипед уже недоступен. Выберите другой.')
        previous={**r}
        r['bike_swaps']=[*(r.get('bike_swaps') or []),{'bike':r['bike'],'date':str(t)}]
        r['pays']=[{**payment,'bike':payment.get('bike') or r['bike']} for payment in r.get('pays') or []]
        r['bike']=bi
        put(i,'rent',r,a,by,previous)
        return {}
    if a in ('rent_pause','rent_resume','rent_cancel_pause'):
        i,r=get('rent',b.get('id'));need_v(b,r)
        if r['status']!='active' or r.get('waiting'):raise Bad('Аренда не активна.')
        old=json.loads(json.dumps(r))
        k=paidn(r)+1
        pauses=r.setdefault('rental_pauses',[])
        pause=pending_rental_pause(r,t)
        existing=next_rental_pause(r,k)
        if a=='rent_pause':
            if pause:return {}
            if existing:raise Bad('Откройте «Продлить паузу» в карточке аренды.')
            if k==1 or dstate(r,t)['dl']:
                raise Bad('Для паузы нужен оплаченный период без остатка долга.')
            updated=set_rental_pause_start(r,k,None,b.get('from'),t)
            set_rental_resume(updated,b,t)
            pauses.append(updated)
        elif a=='rent_cancel_pause':
            if not pause:raise Bad('Пауза уже закончилась.')
            if D(pause['from'])<=t:raise Bad('Пауза уже началась. Укажите дату возобновления.')
            pauses.remove(pause)
        else:
            if not existing or (not pause and dstate(r,t)['dl']):
                raise Bad('Продление паузы недоступно.')
            updated=set_rental_pause_start(r,k,existing,b.get('from') if pause else None,t)
            set_rental_resume(updated,b,t)
            if not pause and updated.get('resume') and D(updated['resume'])<=t:
                raise Bad('Последний день паузы должен быть сегодня или позже.')
            pauses[pauses.index(existing)]=updated
        if not pause and a!='rent_cancel_pause':
            void_bills(i,by)
            for qid,q in kind('qr'):
                if q.get('rent')==i and q.get('status')=='open':
                    put(qid,'qr',{**q,'status':'void'},'qr-void',by,q)
        put(i,'rent',r,a,by,old);return {}
    if a in ('return_quote','refund_paid'):
        i,r=get('rent',b.get('id'));need_v(b,r)
        if a=='return_quote':
            if r['status']!='active':raise Bad('Аренда уже закрыта')
            return return_settlement(r,return_day(r,b.get('date'),t))
        if r['status']=='active' or refund_balance(r)<=0:raise Bad('Нет суммы к возврату')
        paid=day(b.get('date'))
        if not D(r['closed'])<=paid<=t:raise Bad('Укажите дату выплаты от даты сдачи до сегодня.')
        amount=num(b.get('amt'),.01,refund_balance(r))
        put(i,'rent',{**r,'refunds':refunds(r)+[{'amt':amount,'date':str(paid)}]},'refund-paid',by,r)
        return {}
    if a in('pay','paydebt','qr','qrcancel','return','waitreturn','returnack','rates','rentnote','seize','price','defer','undefer','contract','fix','paydel','nopen','waive','paypart','paydl','bill','billvoid','billpaid'):
        i,r=get('rent',b.get('id'));need_v(b,r);o=json.loads(json.dumps(r))
        act_=r.get('status')=='active'
        if a in('pay','qr','return','waitreturn','rates','seize','price','defer','undefer','fix','nopen','waive','paypart','paydl','bill','billvoid','billpaid') and not act_ and not(a=='qr' and r.get('debt')):raise Bad('Аренда уже закрыта')
        if a=='rentnote':
            r['note']=txt(b.get('note'),500);put(i,'rent',r,'rentnote',by,o);return {}
        if a=='waitreturn':
            if r.get('waiting'):return {}
            r['waiting']=str(t)
            if r.get('return_request'):
                r['return_plan']=r.pop('return_request')['date']
            void_bills(i,by)
            close_requests(i,by)
            put(i,'rent',r,'waitreturn',by,o);return {}
        if a=='returnack':
            if not act_ or not r.get('return_request'):raise Bad('Заявки на возврат нет')
            if r['return_request'].get('ack'):return {}
            r['return_request']['ack']=True;r['return_request']['by']=by
            put(i,'rent',r,'returnack',by,o)
            tell(r['client'],f"Заявка на возврат {dm(r['return_request']['date'])} просмотрена. Свяжитесь с нами для согласования времени.")
            return {}
        if act_ and r.get('waiting') and a not in ('return','contract','qrcancel','seize'):
            raise Bad('Аренда ждёт возврата')
        if act_ and pending_rental_pause(r,t) and a in ('pay','qr','fix','paydel','paypart','paydl','bill','billpaid','defer'):
            raise Bad('Оплата и изменение графика доступны после возобновления аренды.')
        if a=='rates':
            values=b.get('rates')
            if values=={}:r.pop('rates',None)
            else:r['rates']=rate_prices(values)
            k=paidn(r)+1
            schedule=b.get('schedule')
            if schedule is not None:
                if not isinstance(schedule,dict):raise Bad('Укажите базовый период и цену')
                ty=schedule.get('type')
                if ty not in BASE_TERMS:raise Bad('Неверный период')
                price=num(schedule.get('price'),1)
                price=(r.get('rates') or {}).get(ty,price)
                if (ty,price)!=recurring_plan(r,k):set_plan(r,k,ty,price,t,by)
            if 'first' in b:
                first=b['first']
                if first is None or first=='':(r.get('once') or {}).pop(str(k),None)
                else:r.setdefault('once',{})[str(k)]=num(first,1)
            put(i,'rent',r,'rates',by,o);return {}
        if a=='pay':
            n=integer(b.get('n',1),1,24)
            m=b.get('method')
            if m not in('cash','transfer','qr'):raise Bad('Выберите способ оплаты')
            term=b.get('term') or None
            q=term_quote(r,n,term,t);check_contract_quote(r,q);check_amount(b,q['amt'],q)
            addpay(r,1 if term else n,q['amt'],q['pen'],m,by,term=term,discount_info=q);put(i,'rent',r,'pay',by,o)
            void_bills(i,by,period_only=True);close_requests(i,by)
            # открытые QR этой аренды больше не действуют
            for j,x in kind('qr'):
                if x.get('rent')==i and x.get('status')=='open':ox=dict(x);x['status']='void';put(j,'qr',x,'qr-void',by,ox)
            return {'amt':q['amt']}
        if a=='paypart':
            # частичная оплата следующего периода: период засчитан, остаток — долг со сроком доплаты
            m=b.get('method')
            if m not in('cash','transfer'):raise Bad('Выберите способ оплаты')
            amt=num(b.get('amt'),0.01);q=term_quote(r,1,on=t)
            check_amount(b,q['amt'],q)
            if amt+0.005>=q['amt']:raise Bad('Это полная сумма — примите обычную оплату')
            apply_money(r,'period',amt,m,by,on=t)
            void_bills(i,by,period_only=True);close_requests(i,by)
            put(i,'rent',r,'paypart',by,o);return {'debt':cash(q['amt']-amt)}
        if a=='paydl':
            m=b.get('method')
            if m not in('cash','transfer'):raise Bad('Выберите способ оплаты')
            amt=num(b.get('amt'),0.01);tot=dstate(r,t)['dl']
            if not tot:raise Bad('Долга нет')
            if amt>tot+0.005:raise Bad(f'Долг всего {rub(tot)}')
            apply_money(r,'debt',amt,m,by);put(i,'rent',r,'paydl',by,o);return {'left':dstate(r,t)['dl']}
        if a=='bill':
            k=b.get('kind');amt=num(b.get('amt'),0.01)
            if k=='period':
                check_contract_quote(r,term_quote(r,1,on=t))
                q=quote(r,1)
                if amt>q['amt']+0.005:raise Bad(f"Платёж за период {rub(q['amt'])}, больше выставить нельзя")
                if amt+0.005<q['amt'] and ro=='admin' and 'partial' not in P:raise PermissionError
            elif k=='debt':
                tot=dstate(r,t)['dl']
                if not tot:raise Bad('Долга нет')
                if amt>tot+0.005:raise Bad(f'Долг всего {rub(tot)}')
            else:raise Bad('Выберите, за что платёж')
            for j,x in kind('bill'):
                if x.get('rent')==i and x.get('status')=='open':raise Bad('У клиента уже есть неоплаченный выставленный платёж. Отмените его или отметьте оплату.')
            bi=nid();put(bi,'bill',{'rent':i,'client':r['client'],'kind':k,'amt':amt,'status':'open','ts':now().isoformat(timespec='seconds'),'by':by,
                'base':paidn(r),'discount_id':q.get('discount_id') if k=='period' else None,
                'quote':quote_stamp(term_quote(r,1)) if k=='period' else None},'bill',by)
            tell(r['client'],f'Вам выставлен платёж {rub(amt)}. Оплатить можно в приложении.');return {'id':bi}
        if a in('billvoid','billpaid'):
            j,x=get('bill',b.get('bill'))
            if x.get('rent')!=i or x.get('status')!='open':raise Bad('Платёж уже закрыт')
            ox=dict(x)
            if a=='billvoid':x['status']='void';put(j,'bill',x,'bill-void',by,ox);return {}
            if not bill_current(r,x):raise Bad('Условия платежа изменились. Выставьте платёж заново.')
            m=b.get('method')
            if m not in('cash','transfer'):raise Bad('Выберите способ оплаты')
            left=apply_money(r,x['kind'],x['amt'],m,by,on=t)
            if left or len(r.get('pays') or [])==len(o.get('pays') or []):raise Bad('Сумма счёта больше остатка. Выставьте счёт на актуальную сумму.')
            r['pays'][-1]['bill']=j
            if x['kind']=='period':close_requests(i,by)
            x['status']='paid';x['paid']=now().isoformat(timespec='seconds');put(j,'bill',x,'bill-paid',by,ox);put(i,'rent',r,'billpaid',by,o);return {'left':left}
        if a=='paydebt':
            if act_ or not r.get('debt'):raise Bad('Долга нет')
            m=b.get('method') if b.get('method') in('cash','transfer','qr') else 'cash'
            pay_closed_debt(r,r['debt'],m,by)
            put(i,'rent',r,'paydebt',by,o);return {}
        if a=='qr':
            if b.get('bill'):
                j,x=get('bill',b['bill'])
                if x.get('rent')!=i or x.get('status')!='open':raise Bad('Платёж уже закрыт')
                return {'qr':new_qr(i,r,0,by,bill=(j,x))}
            n=0 if (not act_ or b.get('debtonly')) else integer(b.get('n',1),1,12)
            term=(b.get('term') or None) if n else None
            return {'qr':new_qr(i,r,1 if term else n,by,debt=bool(b.get('debt')),term=term,expected=b.get('expected'),expected_quote=b.get('expected_quote'))}
        if a=='qrcancel':
            j,x=get('qr',b.get('qr'))
            if x.get('rent')!=i:raise Bad('QR относится к другой аренде')
            if x.get('status')=='open':ox=dict(x);x['status']='void';put(j,'qr',x,'qr-void',by,ox)
            return {}
        if a=='paydel':
            ps=r.get('pays') or []
            k=integer(b.get('k',-1),-1,max(0,len(ps)-1))
            if not 0<=k<len(ps):raise Bad('Платёж не найден')
            payment=ps[k]
            if payment.get('old') or (ro=='admin' and payment.get('method') not in ('cash','transfer')):raise PermissionError
            if payment.get('qr'):raise Bad('Подтверждённая оплата по СБП хранится в истории. Возврат денег оформляется отдельно.')
            if k!=len(ps)-1:raise Bad('Сначала удалите более поздние платежи этой аренды, чтобы не нарушить сроки и остаток долга.')
            if act_ and any(pause['k']>paidn(r)-payment.get('n',0)+1 for pause in r.get('rental_pauses') or []):
                raise Bad('Этот платёж предшествует паузе в аренде. Удаление изменит график.')
            undo=payment.get('undo')
            if not undo and payment.get('kind') in ('part','debt'):undo=legacy_undo(i,payment,ledger(r))
            if undo:
                if ledger(r)!=undo['after']:raise Bad('После платежа изменился долг или аренда была завершена. Автоматическая отмена небезопасна: сначала проверьте историю.')
            elif payment.get('kind') in ('part','debt'):
                raise Bad('Для старого платежа нет данных, позволяющих точно восстановить долг. Автоматическое удаление недоступно.')
            elif not act_:raise Bad('Нельзя удалить оплату периода завершённой аренды.')
            if payment.get('discount_offer'):
                ci,c=get('client',r['client']);old=json.loads(json.dumps(c))
                if c.get('discount'):raise Bad('Сначала отмените новую скидку клиента, чтобы восстановить скидку удаляемой оплаты.')
                c['discount']=payment['discount_offer'];put(ci,'client',c,'discount-restored',by,old)
            if undo:
                previous=undo['before']
                r.update(dl=previous['dl'],debt=previous['debt'])
                if previous.get('debt_pen'):r['debt_pen']=previous['debt_pen']
                else:r.pop('debt_pen',None)
            ps.pop(k);void_bills(i,by,period_only=True)
            bid=payment.get('bill')
            if not bid:
                # Старые ручные оплаты счёта можно опознать по журналу аренды и дате зачёта.
                for previous,updated in db.execute("select old,new from log where id=? and (act='billpaid' or act like 'billpaid@%') order by rowid desc",(i,)):
                    original=json.loads(previous or '{}').get('pays') or []
                    if len(original)==k and payment in (json.loads(updated or '{}').get('pays') or [])[k:]:
                        candidates=[key for key,entry in kind('bill') if entry['rent']==i and entry['amt']==payment['amt']
                                    and entry.get('paid')==payment['ts'] and entry['status']=='paid']
                        if len(candidates)==1:bid=candidates[0]
                        break
            bill=doc(bid) if bid else None
            if bill and bill.get('rent')==i and bill['status']=='paid':
                updated={**bill,'status':'void'}
                updated.pop('paid',None)
                put(bid,'bill',updated,'bill-void',by,bill)
            put(i,'rent',r,'paydel',by,o);return {}
        if a=='price':
            p=num(b.get('price'),1);k=paidn(r)+1;ty=b.get('type') or plan(r,k)[0]
            if ty not in BASE_TERMS:raise Bad('Неверный период')
            if b.get('once'):
                if ty!=plan(r,k)[0]:raise Bad('Разовая цена не меняет период')
                r.setdefault('once',{})[str(k)]=p
            else:
                if r.get('rates'):r['rates'][ty]=p
                set_plan(r,k,ty,p,t,by)
                r.get('once',{}).pop(str(k),None)
            put(i,'rent',r,'price',by,o);return {}
        if a=='nopen':
            if b.get('on'):raise Bad('Можно списать уже начисленную неустойку в карточке аренды.')
            if not r.get('nopen'):return {}
            pauses=r.setdefault('pen_pauses',[]) or [{'from':r['start']}]
            yesterday=str(t-dt.timedelta(days=1))
            r['pen_pauses']=[{**pause,'until':pause.get('until') or yesterday}
                             for pause in pauses if pause.get('until') or pause['from']<=yesterday]
            r['nopen']=False
            put(i,'rent',r,'nopen',by,o);return {}
        if a=='waive':
            st=rstate(r,t);amt=cash(st['pen']+st['dpen'])
            if not amt:return {'amt':0}
            r['waive']=str(t);r.setdefault('waived',[]).append({'date':str(t),'amt':amt,'by':by})
            for it in r.get('dl') or []:it['pen']=0;it['pdate']=str(t)
            r['dl']=[it for it in r.get('dl') or [] if it['amt']>0.005]
            put(i,'rent',r,'waive',by,o)
            for j,q in kind('qr'):
                if q.get('rent')==i and q.get('status')=='open' and not qr_available(r,q,t):
                    put(j,'qr',{**q,'status':'void'},'qr-void',by,q)
            return {'amt':amt}
        if a=='undefer':
            yesterday=str(t-dt.timedelta(days=1))
            r['defer']=[{**x,'until':min(x['until'],yesterday)} for x in r.get('defer') or [] if D(x['from'])<t]
            put(i,'rent',r,'undefer',by,o);return {}
        if a=='contract':
            r['contract']=txt(b.get('contract'),40);put(i,'rent',r,'contract',by,o);return {}
        if a=='fix':
            nx=day(b.get('next'));cur=D(rstate(r,t)['next'])
            if nx<D(r.get('issued') or r['start']):raise Bad('Дата оплаты не может быть раньше выдачи')
            if nx==cur:return {}
            try:
                resume=next_rental_pause(r,paidn(r)+1)
                desired_start=nx if resume and resume.get('resume') else nx+dt.timedelta(days=1)
                if not paidn(r) and str(nx)==(r.get('issued') or r['start']) and not r.get('free'):desired_start=nx
                r['shift']=integer(r.get('shift',0)+(desired_start-pstart(r,paidn(r)+1)).days,
                                   -MAX_SCHEDULE_SHIFT,MAX_SCHEDULE_SHIFT)
                term_quote(r,24,on=t)
            except (Bad,ValueError,OverflowError):raise Bad('Дата оплаты выходит за допустимый диапазон')
            put(i,'rent',r,'fix',by,o,audit={'from':str(cur),'to':str(nx)});return {}
        st=rstate({**r,'waiting':r.get('waiting') or str(t)},t)
        if a=='return':
            returned=return_day(r,b.get('date'),t)
            calc=return_settlement(r,returned)
            proposed=b.get('refund_due',b.get('refund'))
            refund_cap=calc['max_refund'] if calc['max_refund'] is not None else 10**8
            ref=num(proposed,0,refund_cap) if proposed not in (None,'') else (0 if calc['manual'] else calc['refund'])
            accrued=calc['penalty']
            default_debt=calc['debt'] if 'refund_due' in b else 0
            debt=num(b.get('debt',default_debt) or 0)
            debt_pen=b.get('debt_pen')
            if debt_pen in (None,''):debt_pen=accrued if debt==calc['debt'] else 0
            debt_pen=num(debt_pen,0,min(debt,accrued))
            r.update(status='closed',closed=str(returned),debt=debt,refund_due=ref,debt0=calc['debt'],dl=[])
            if ref and b.get('refund_paid') is True:
                r['refunds']=[{'amt':ref,'date':str(t)}]
            elif ref and b.get('refund') not in (None,''):
                r['refund']={'amt':ref,'date':str(t)}
            if debt_pen:r['debt_pen']=debt_pen
            if r.get('return_request'):r['return_plan']=r.pop('return_request')['date']
            void_bills(i,by);close_requests(i,by)
            put(i,'rent',r,'return',by,o);return {}
        if a=='seize':
            if b.get('confirm')!='ИЗЪЯТЬ':raise Bad('Нужно подтверждение')
            r.update(status='seized',closed=str(t),debt=0,writeoff=cash(st['rent_due']+st['dl']),dl=[])
            r.pop('return_request',None)
            void_bills(i,by);close_requests(i,by)
            put(i,'rent',r,'seize',by,o);return {}
    if a=='bankcheck':
        i,q=get('qr',b.get('id'))
        if not qr_needs_statement(q,t):raise Bad('Этот QR уже сверён или ещё проверяется автоматически.')
        if b.get('paid') is True:
            paid_date=statement_date(b.get('paid_date'),q,t)
            if num(b.get('amt'),.01)!=q['amt']:
                raise Bad('Сумма в выписке отличается от суммы QR. Проверьте идентификатор операции.')
            on_paid(i,q,paid_date=paid_date)
        elif b.get('paid') is False:
            put(i,'qr',{**q,'status':'void','checked':str(t)},'qr-statement-no-payment',by,q)
        else:raise Bad('Укажите результат сверки.')
        return {}
    if a=='unk':
        i,u=get('unk',b.get('id'));o=dict(u)
        if u.get('status')!='open':raise Bad('Уже разобрано')
        if b.get('do') in ('apply','debt'):
            ri,r=get('rent',u['rent']);ro_=json.loads(json.dumps(r))
            q=doc(u['qr']) if u.get('qr') else None
            needs_date=u.get('needs_date',bool(q and u['ts'][:10]!=q['date']))
            if needs_date and not b.get('paid_date'):raise Bad('Укажите дату поступления по выписке Точки.')
            if b.get('paid_date'):
                on=statement_date(b['paid_date'],q,t)
                u.update(ts=dt.datetime.combine(on,dt.time(),MSK).isoformat(timespec='seconds'),needs_date=False)
            else:on=D(u['ts'][:10])
            bill=doc(q['bill']) if q and q.get('bill') else None
            to_debt=b.get('do')=='debt' or bool(bill and bill['kind']=='debt') or bool(q and not q['n'] and q.get('dpart'))
            if r.get('status')=='active':
                if r.get('waiting'):raise Bad('Аренда ждёт возврата')
                if pending_rental_pause(r,t):raise Bad('Зачтите оплату после возобновления аренды.')
                if to_debt:
                    if any(it.get('pdate','')>str(on) for it in r.get('dl') or []):
                        raise Bad('После этой даты долг уже был пересчитан. Сверьте последующие оплаты перед зачётом.')
                    if u['amt']>dstate(r,on)['dl']:raise Bad('Поступление больше остатка долга. Проверьте сумму.')
                    apply_money(r,'debt',u['amt'],'qr',by,qr=u.get('qr'),on=on,ts=u['ts'])
                else:
                    if q and q.get('base',paidn(r))!=paidn(r) and b.get('use_next') is not True:
                        raise Bad('Исходный срок уже закрыт. Подтвердите, если нужно зачесть деньги в другой срок.')
                    if on<D(r.get('issued') or r['start']):raise Bad('Дата поступления раньше выдачи велосипеда.')
                    term=b.get('term')
                    n=1 if term else integer(b.get('n',1),1,24)
                    terms=term_quote(r,n,term,on)
                    if u['amt']>terms['amt']:
                        raise Bad('Сумма поступления выше суммы выбранного срока. Проверьте период и остаток.')
                    apply_money(r,'period',u['amt'],'qr',by,qr=u.get('qr'),on=on,ts=u['ts'],term=term,n=n)
                    void_bills(ri,by,period_only=True);close_requests(ri,by)
            else:
                if u['amt']>r.get('debt',0):raise Bad('Поступление больше остатка долга. Проверьте сумму.')
                pay_closed_debt(r,u['amt'],'qr',by,qr=u.get('qr'),ts=u['ts'])
            payment=r['pays'][-1]
            if u.get('fees'):payment['fees']=u['fees']
            if u.get('bank_mode'):payment['bank_mode']=u['bank_mode']
            if q and bill and (bill['kind']=='debt' or not to_debt) and cash(u['amt'])==bill['amt']:
                put(q['bill'],'bill',{**bill,'status':'paid','paid':u['ts']},'bill-paid',by,bill)
                payment['bill']=q['bill']
            if q:
                updated={**q,'paid_on':q.get('paid_on') or str(on),'result':'applied'}
                if updated!=q:put(u['qr'],'qr',updated,'qr-statement-date',by,q)
            put(ri,'rent',r,'unk-apply',by,ro_);u['status']='applied';u['to']=ri
        elif b.get('do')=='done':
            u['status']='done';u['note']=txt(b.get('note'),200)
            q=doc(u['qr']) if u.get('qr') else None
            if q and q.get('result')=='review':put(u['qr'],'qr',{**q,'result':'reviewed'},'qr-reviewed',by,q)
        else:raise Bad('Укажите, как разобрать платёж')
        put(i,'unk',u,'unk',by,o);return {}
    if a=='cfg':
        old=doc('cfg');c=cfg();o=json.loads(json.dumps(old or {}))
        if 'renewal_rates' in b:
            c['renewal_rates']=rate_prices(b['renewal_rates'])
            c['week']=c['renewal_rates']['w'];c['month']=c['renewal_rates']['m']
        else:
            for k in ('week','month'):c[k]=num(b.get(k,c[k]),1)
        rate=num(b.get('pen',c['pen']),0,100)
        if rate!=c['pen']:
            effective=str(t+dt.timedelta(days=1))
            rates=c.get('pen_rates') or [{'from':'0001-01-01','rate':c['pen']}]
            c['pen_rates']=[x for x in rates if x['from']<effective]+[{'from':effective,'rate':rate}]
            c['pen']=rate
        for k in ('tax','acq','receipt','card_acq',*OFFLINE_FEES):c[k]=num(b.get(k,c.get(k,0)),0,100)
        for key,high in (('cdef',3),('grace',10)):
            if key in b:integer(b[key],0,high)
        c['archdays']=integer(b.get('archdays',c['archdays']),0,365)
        c['cphone']=txt(b.get('cphone',c['cphone']),30)
        for field,label in (('ctg','Telegram'),('cmax','МАКС')):
            if field in b:
                value=txt(b[field],2048)
                link=chat_url(value,telegram=field=='ctg')
                if value and not link:raise Bad(f'Укажите действующую HTTPS-ссылку для контакта в {label}')
                c[field]=link
        if 'bot_info' in b:c['bot_info']=normalize_bot_info(b['bot_info'])
        c['nown']=bool(b.get('nown',c['nown']));c['ncli']=bool(b.get('ncli',c['ncli']))
        if isinstance(b.get('cats'),list):c['cats']=[txt(x,40) for x in b['cats'] if txt(x,40)][:30] or DEF['cats']
        if isinstance(b.get('tochka'),dict):
            tc=dict(c.get('tochka') or {});x=b['tochka']
            if 'customer' in x:
                customer=txt(x['customer'],20);retailer=txt(x.get('retailer'),30)
                if customer and not re.fullmatch(r'[A-Za-z0-9]{1,9}',customer):raise Bad('Проверьте customerCode из Точка.API.')
                if retailer and not re.fullmatch(r'[0-9]{15}',retailer):raise Bad('merchantId интернет-эквайринга должен содержать 15 цифр.')
                modes=x.get('modes')
                if not isinstance(modes,list) or not modes or any(v not in ('card','sbp') for v in modes):
                    raise Bad('Выберите карту или СБП для оплаты.')
                tc.update(customer=customer,retailer=retailer,modes=list(dict.fromkeys(modes)))
            if x.get('jwt'):tc['jwt']=str(x['jwt']).strip()[:5000]
            if x.get('clear'):tc={}
            tc.setdefault('hook',secrets.token_urlsafe(18)) if tc else None
            c['tochka']=tc
        c['_v']=(old or {}).get('_v',0)+1;save('cfg','cfg',c)
        if (o.get('tochka') or {}).get('jwt'):o['tochka']['jwt']='***'
        lg=dict(c)
        if (lg.get('tochka') or {}).get('jwt'):lg['tochka']=dict(lg['tochka'],jwt='***')
        if isinstance(b.get('tochka'),dict) and b['tochka'].get('jwt'):lg['_audit']={'bank_key_changed':True}
        write_log('cfg',by,'cfg',o,lg);return {}
    if a=='admin':
        i=str(b.get('id') or nid());old=None
        if b.get('id'):
            i,old=get('admin',i);old['perms']=admin_permissions(old.get('perms') or [])
        nm=txt(b.get('name'),60);ph=txt(b.get('phone'),30)
        if not nm or not digits(ph):raise Bad('Укажите имя и телефон')
        pl=b.get('perms') if isinstance(b.get('perms'),list) else []
        d={'name':nm,'phone':ph,'perms':admin_permissions(pl),'tg':(old or {}).get('tg'),'tgu':(old or {}).get('tgu',''),'disabled':bool(b.get('disabled')),'created':(old or {}).get('created',str(t)),'m2':1}
        put(i,'admin',d,'admin',by,old);return {'id':i}
    if a=='admindel':
        i,d=get('admin',b.get('id'));db.execute('delete from docs where id=?',(i,))
        db.execute('delete from inv where client=?',('adm:'+i,))
        write_log('admindel',by,i,old=d);return {}
    raise Bad('Неизвестное действие')
def client_act(cid,b):
    a=active_of('client',cid)
    if not a:raise Bad('Активной аренды нет')
    i,r=a
    if r.get('waiting'):raise Bad('Аренда ждёт возврата')
    if b.get('a') in ('return_request','return_cancel'):
        old=json.loads(json.dumps(r))
        if b['a']=='return_cancel':
            r.pop('return_request',None);put(i,'rent',r,'return-cancel','клиент',old)
            say(f"Клиент {(doc(cid) or {}).get('name','')} отменил заявку на возврат.");return {}
        date=day(b.get('date'));t=today()
        if date<t or date>t+dt.timedelta(days=365):raise Bad('Выберите дату возврата от сегодня до года вперёд')
        r['return_request']={'date':str(date),'note':txt(b.get('note'),200),'ts':now().isoformat(timespec='seconds'),'ack':False}
        put(i,'rent',r,'return-request','клиент',old)
        say(f"Заявка на возврат: {(doc(cid) or {}).get('name','')}, {dm(date)}. Велосипед {(doc(r['bike']) or {}).get('num','')}. Посмотрите заявку в приложении.")
        return {}
    if pending_rental_pause(r,today()):raise Bad('Оплата доступна после возобновления аренды.')
    if b.get('a')=='quote':
        n=integer(b.get('n',1),1,6)
        return payment_quote(r,n,b.get('term'),bool(b.get('debt')))
    if b.get('a')=='qr' and b.get('bill'):
        j,x=get('bill',b['bill'])
        if x.get('rent')!=i or x.get('status')!='open':raise Bad('Платёж уже закрыт')
        return {'qr':new_qr(i,r,0,'клиент',bill=(j,x),receipt_email=b.get('receipt_email'))}
    if b.get('a')=='qr' and b.get('debtonly'):
        if not r.get('dl'):raise Bad('Долга нет')
        return {'qr':new_qr(i,r,0,'клиент',receipt_email=b.get('receipt_email'))}
    if b.get('a')=='qr':
        n=integer(b.get('n',1),1,6)
        term=b.get('term') or None
        if term:n=1
        return {'qr':new_qr(i,r,n,'клиент',debt=bool(b.get('debt')),term=term,
                            expected=b.get('expected'),expected_quote=b.get('expected_quote'),receipt_email=b.get('receipt_email'))}
    if b.get('a')=='req':raise Bad('Заявки на отсрочку отключены.')
    raise Bad('Неизвестное действие')
# ---------- копии ----------
def dump():
    with L:
        ds=[]
        for i,k,x in db.execute('select id,kind,data from docs'):
            d=json.loads(x)
            if k=='cfg' and d.get('tochka'):d=dict(d,tochka={**d['tochka'],'jwt':'','hook':''})
            ds.append({'id':i,'kind':k,'data':d})
        log=[]
        for ts,act_,i,old,new in db.execute('select ts,act,id,old,new from log'):
            if i=='cfg':
                def safe_config_log(value):
                    try:
                        entry=json.loads(value)
                        if entry.get('tochka'):entry['tochka']={**entry['tochka'],'jwt':'***','hook':'***'}
                        return json.dumps(entry,ensure_ascii=False)
                    except (AttributeError,TypeError,ValueError):return None
                old,new=safe_config_log(old),safe_config_log(new)
            log.append([ts,act_,i,old,new])
        return json.dumps({'v':1,'app':'rent','ts':now().isoformat(),'docs':ds,'bind':[[a,c] for a,c in db.execute('select tg,client from bind')],
            'log':log},ensure_ascii=False).encode()
IMG={};DL={};TTL=int(os.environ.get('DL_TTL','120'));BS=DATA+'/last_download.json'
def prune_download_links(at):
    for token in [token for token,(expires,_) in DL.items() if expires<=at]:
        DL.pop(token,None)

def send_backup(handler,token,metadata_only=False):
    ip=('dl',handler.ip())
    current=time.time()
    with L:
        prune_download_links(current)
        failures=FAIL[ip]=[at for at in FAIL.get(ip,[]) if at>current-600]
        link=DL.get(token)
        allowed=link is not None and len(failures)<10
        if not allowed:failures.append(current)
    if not allowed:
        return handler.send(404,b'',x={'Cache-Control':'no-store'})
    _,filename=link
    headers={
        'Content-Disposition':f'attachment; filename="{filename}"',
        'Access-Control-Allow-Origin':'https://web.telegram.org',
        'Access-Control-Expose-Headers':'Content-Disposition',
        'Cache-Control':'no-store',
    }
    handler.send(200,dump(),'application/octet-stream',headers)
    if not metadata_only:bset()

def bget():
    try:
        with open(BS) as file:return json.load(file)
    except Exception:return None
def bset():
    try:
        with L:
            with open(BS+'.tmp','w') as file:json.dump({'ts':now().isoformat()},file)
            os.replace(BS+'.tmp',BS)
    except Exception as e:print('bset',e)
def backup_status(on=None):
    current=on or now()
    if current.tzinfo is None:current=current.replace(tzinfo=MSK)
    try:
        saved=bget()
        if not isinstance(saved,dict):raise ValueError
        last=dt.datetime.fromisoformat(saved['ts'])
        if last.tzinfo is None:last=last.replace(tzinfo=MSK)
        last=last.astimezone(MSK)
        if last>current:raise ValueError
        following=last+dt.timedelta(days=3)
        return {'due':current>=following,'last':last.isoformat(),'next':following.isoformat(),'interval_days':3}
    except (ValueError,TypeError,KeyError):
        return {'due':True,'last':None,'next':None,'interval_days':3}
def snap(pre):
    b=sqlite3.connect(f'{BK}/{pre}-{now():%Y-%m-%d-%H%M%S-%f}-{nid()}.db')
    try:db.backup(b)
    finally:b.close()
    for f in sorted(x for x in os.listdir(BK) if x.startswith(pre+'-'))[:-(30 if pre=='app' else 5)]:os.remove(f'{BK}/{f}')
def validate_backup(items):
    """Проверяем расчётные поля и связи до замены рабочей базы. Старые необязательные поля допустимы."""
    records={x['id']:(x['kind'],x['data']) for x in items}
    busy_bikes=set();busy_clients=set()
    def amount(value):
        if type(value) not in (int,float) or abs(num(value,0,10**12)-value)>0.0001:raise Bad('Неверная денежная сумма')
    def date(value):
        if not isinstance(value,str) or str(day(value))!=value:raise Bad('Неверная дата')
    def period(value):
        if 'paid' in value:amount(value['paid'])
        if set(value)=={'paid'}:return
        date(value['from']);date(value['to']);amount(value['price'])
        if value['to']<value['from'] or value.get('paid',0)>value['price']:
            raise Bad('Неверный оплаченный интервал')
    def ref(value,kind_):
        if records.get(value,(None,))[0]!=kind_:raise Bad('Нарушена связь '+kind_)
    for i,(k,d) in records.items():
        json.dumps(d,allow_nan=False)
        if (k=='cfg')!=(i=='cfg'):raise Bad('Неверные настройки')
        for key in ('amt','cost','price','debt','debt0','writeoff'):
            if key in d:amount(d[key])
        for key in ('date','bought','gone','issued','start','closed','waiting','waive','arch','created','purged','return_plan','contract_limit'):
            if d.get(key):date(d[key])
        if k=='cfg':
            for key in ('pen','tax','acq','receipt','card_acq','week','month',*OFFLINE_FEES):
                if key in d:
                    amount(d[key])
                    num(d[key],0,10**8 if key in ('week','month') else 100)
            for key,hi in (('grace',10),('ddays',60),('archdays',365),('cdef',3)):
                if key in d:integer(d[key],0 if key!='ddays' else 1,hi)
            if 'renewal_rates' in d:rate_prices(d['renewal_rates'])
            if 'pen_rates' in d:
                starts=[]
                for rate in d['pen_rates']:
                    date(rate['from']);num(rate['rate'],0,100);starts.append(rate['from'])
                if not starts or starts[0]!='0001-01-01' or starts!=sorted(set(starts)):
                    raise Bad('Неверная история ставок неустойки')
            if 'tochka' in d and not isinstance(d['tochka'],dict):raise Bad('Неверные настройки банка')
            if 'bot_info' in d:normalize_bot_info(d['bot_info'])
            if 'cats' in d and (not isinstance(d['cats'],list) or not d['cats'] or any(not isinstance(x,str) for x in d['cats'])):
                raise Bad('Неверные категории расходов')
        if k=='bike':
            if d.get('status','free') not in ('free','repair','sold','off','rent'):raise Bad('Неверный статус велосипеда')
            if d.get('sale'):
                amount(d['sale']['amt']);date(d['sale']['date'])
                if d.get('status')!='sold':raise Bad('Продажа без архива')
        if k=='client' and d.get('discount'):
            amount(d['discount']['amt'])
            if not ID.fullmatch(str(d['discount']['id'])):raise Bad('Неверная скидка')
        if k=='rent':
            if d.get('status') not in ('active','closed','seized') or d.get('type') not in BASE_TERMS:raise Bad('Неверная аренда')
            if 'debt_pen' in d:
                amount(d['debt_pen'])
                if d['debt_pen']>d.get('debt',0):raise Bad('Неустойка превышает долг')
            if d.get('status')=='active':
                ref(d['bike'],'bike');ref(d['client'],'client')
                date(d['start'])
                amount(d['price'])
                if d['bike'] in busy_bikes or d['client'] in busy_clients:raise Bad('Две активные аренды одного велосипеда или клиента')
                busy_bikes.add(d['bike']);busy_clients.add(d['client'])
                if records[d['bike']][1].get('status') in ('sold','off'):raise Bad('Аренда архивного велосипеда')
                if records[d['client']][1].get('arch'):raise Bad('Аренда архивного клиента')
            elif not isinstance(d.get('start') or d.get('issued'),str):raise Bad('Нет даты выдачи')
            integer(d.get('base',0),0,100000)
            if 'shift' in d:integer(d['shift'],-MAX_SCHEDULE_SHIFT,MAX_SCHEDULE_SHIFT)
            if d.get('rates'):rate_prices(d['rates'])
            if d.get('initial'):
                if d['initial']['term'] not in TERM_DAYS:raise Bad('Неверный первый срок')
                amount(d['initial']['price'])
            for value in (d.get('once') or {}).values():amount(value)
            for p in d.get('pays') or []:
                integer(p.get('n',0),0,400);amount(p['amt']);amount(p.get('pen',0))
                dt.datetime.fromisoformat(p['ts'])
                for interval in p.get('periods',[]):period(interval)
                if p.get('due'):date(p['due'])
                if p.get('term') and (p['term'] not in TERM_DAYS or p.get('n')!=1):raise Bad('Неверный оплаченный срок')
                if p.get('method') not in ('cash','transfer','qr','discount'):raise Bad('Неверный способ оплаты')
                if p.get('fees'):
                    for fee in ('tax','acq','receipt'):amount(p['fees'][fee])
            previous=0
            for p in d.get('plan') or []:
                n=integer(p['k'],1,100000)
                if n<=previous or p.get('type',d['type']) not in BASE_TERMS:raise Bad('Неверный график')
                amount(p['price']);previous=n
            for it in d.get('dl') or []:
                amount(it['amt']);amount(it.get('pen',0));date(it['due'])
                if it.get('period'):period(it['period'])
                if it.get('pdate'):date(it['pdate'])
                if it.get('pen_from'):
                    date(it['pen_from'])
                    if D(it['pen_from'])!=D(it['due'])+dt.timedelta(days=1):
                        raise Bad('Неверная дата начисления неустойки по долгу')
            for it in d.get('defer') or []:
                date(it['from']);date(it['until'])
                if it['from']>it['until']:raise Bad('Неверная отсрочка')
            periods=d.get('deferred_periods',[])
            if not isinstance(periods,list) or any(type(n) is not int or n<1 for n in periods):
                raise Bad('Неверный период отсрочки')
            for it in d.get('pen_pauses') or []:
                date(it['from'])
                if it.get('until'):date(it['until'])
            for swap in d.get('bike_swaps') or []:
                ref(swap['bike'],'bike');date(swap['date'])
            for payment in d.get('pays') or []:
                if payment.get('bike'):ref(payment['bike'],'bike')
            previous=1
            for pause in d.get('rental_pauses') or []:
                k=integer(pause['k'],2,100001)
                date(pause['from'])
                if 'effective_from' in pause:
                    date(pause['effective_from'])
                    if pause['effective_from']<pause['from']:raise Bad('Неверные даты паузы в аренде')
                integer(pause.get('prepaid_days',0),0,10000000)
                if pause.get('resume'):date(pause['resume'])
                if k<=previous or k>paidn(d)+1 or (pause.get('resume') and pause['resume']<pause['from']) or (not pause.get('resume') and k!=paidn(d)+1):
                    raise Bad('Неверные даты паузы в аренде')
                previous=k
            if 'refund_due' in d:amount(d['refund_due'])
            for refund in refunds(d):amount(refund['amt']);date(refund['date'])
            if d.get('refunds') and sum(Decimal(str(x['amt'])) for x in refunds(d))>Decimal(str(d.get('refund_due',0))):
                raise Bad('Выплата превышает сумму к возврату')
            if d.get('return_request'):date(d['return_request']['date'])
            if d.get('status')=='active':rstate(d)
        if k=='exp':
            date(d['date']);amount(d['amt'])
            if d.get('bike'):ref(d['bike'],'bike')
        if k in ('qr','bill','req','unk'):ref(d['rent'],'rent')
        if k=='qr':
            date(d['date']);amount(d['amt']);integer(d['n'],0,24)
            if d.get('status') not in ('open','paid','void') or not d.get('tid') or not chat_url(d.get('payload')):
                raise Bad('Неверный QR')
        if k=='bill':
            amount(d['amt']);dt.datetime.fromisoformat(d['ts'])
            if d['kind'] not in ('period','debt') or d.get('status') not in ('open','paid','void'):raise Bad('Неверный счёт')
            if d.get('due'):date(d['due'])
        if k=='req':
            integer(d['days'],1,3)
            if d.get('status') not in ('ok','no','pending'):raise Bad('Неверная заявка')
        if k=='unk':amount(d['amt']);dt.datetime.fromisoformat(d['ts'])
def restore(b):
    """Заменяет все данные содержимым файла (копия или файл переноса). Журнал сохраняется. Ключ Точки остаётся текущий."""
    try:
        if not isinstance(b,dict) or b.get('v')!=1 or b.get('app')!='rent':return 400,'Это не файл копии приложения аренды.'
        docs=b['docs'];bind=b.get('bind',[]);lg=b.get('log',[])
        if not isinstance(docs,list) or not isinstance(bind,list) or not isinstance(lg,list) or len(docs)>50000:return 400,'Файл повреждён.'
        seen=set();rows=[]
        for x in docs:
            i,k,d=x['id'],x['kind'],x['data']
            if not isinstance(i,str) or not (ID.fullmatch(i) or i=='cfg') or k not in KINDS or not isinstance(d,dict) or i in seen:return 400,'Файл повреждён: неверная запись.'
            seen.add(i);rows.append((i,k,d))
        validate_backup(docs)
        clients={x['id'] for x in docs if x['kind']=='client' and not x['data'].get('arch')}
        bi=[(integer(a,1,2**52-1),str(c)) for a,c in bind if str(c) in clients]
        lg=[tuple(None if y is None else str(y) for y in r) for r in lg if isinstance(r,list) and len(r)==5][-100000:]
    except Exception:return 400,'Файл повреждён.'
    with L:
        try:
            current=doc('cfg') or {}
            bank=current.get('tochka') or {}
            prepared=[(i,k,json.dumps({**d,'tochka':bank} if k=='cfg' else d,ensure_ascii=False)) for i,k,d in rows]
            if 'cfg' not in seen and bank:prepared.append(('cfg','cfg',json.dumps({'tochka':bank})))
            snap('pre-restore')
            empty=not db.execute('select 1 from log limit 1').fetchone()
            db.execute('delete from docs');db.execute('delete from bind');db.execute('delete from inv')
            db.executemany('insert into docs values(?,?,?)',prepared);db.executemany('insert or replace into bind values(?,?)',bi)
            if empty:db.executemany('insert into log values(?,?,?,?,?)',lg)
            write_log('restore','Вы','',new={'docs':len(rows),'from':b.get('ts')})
            migrate(commit=False)
            snapshot('owner',set(PERMS))
            db.commit()
        except Exception as e:
            db.rollback();print('restore',e);return 500,'Не удалось загрузить, данные не изменены.'
    return 200,len(rows)
# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    def log_message(s,*a):pass
    def send(s,c,b,t='application/json',x=None):
        if isinstance(b,(dict,list)):b=json.dumps(b,ensure_ascii=False).encode()
        s.send_response(c);s.send_header('Content-Type',t);s.send_header('Content-Length',str(len(b)))
        for k,v in {**HD,**(x or {})}.items():s.send_header(k,v)
        s.end_headers()
        if s.command!='HEAD':s.wfile.write(b)
    def ip(s):return s.headers.get('X-Forwarded-For','').split(',')[0].strip() or s.client_address[0]
    def user(s):
        ip=s.ip();t=time.time()
        FAIL[ip]=[x for x in FAIL.get(ip,[]) if x>t-600]
        if len(FAIL[ip])>=10:return None
        u=who(s.headers.get('X-Init',''))
        if u is None:FAIL[ip].append(t)
        return u
    def do_GET(s):
        p=s.path.split('?')[0].split('#')[0]
        if p==PRIVACY_PATH:
            with L:info=bot_info_data(cfg())
            return s.send(200,privacy_page(info).encode('utf-8'),'text/html; charset=utf-8',{'Cache-Control':'no-cache'})
        if p in RENTAL_DOCUMENTS:
            with L:info=bot_info_data(cfg())
            return s.send(200,rental_document_page(p,info).encode('utf-8'),'text/html; charset=utf-8',{'Cache-Control':'no-cache'})
        if p==INFO_PATH:
            with L:settings=cfg()
            return s.send(200,rental_info_page(settings).encode('utf-8'),'text/html; charset=utf-8',{'Cache-Control':'no-cache'})
        if p in('/api/all','/api/me','/api/log'):
            u=s.user()
            if u is None:return s.send(403,{})
            with L:
                ro,x=role(u)
                if p=='/api/all':
                    if ro not in('owner','admin'):return s.send(403,{})
                    permissions=admin_permissions(x[1].get('perms') or []) if ro=='admin' else PERMS
                    r=snapshot(ro,set(permissions))
                    if ro=='admin':r['perms']=permissions
                elif p=='/api/log':
                    if ro!='owner':return s.send(403,{})
                    r=[list(q) for q in db.execute('select ts,act,id,old,new from log order by rowid desc limit 300')]
                elif ro=='owner':
                    reminder=backup_status()
                    r={'role':'owner','backup':{'ts':reminder['last']} if reminder['last'] else None,'backup_reminder':reminder,
                       'empty':not db.execute("select 1 from docs where kind in('rent','bike','client') limit 1").fetchone()}
                elif ro=='admin':r={'role':'admin','name':x[1].get('name',''),'perms':admin_permissions(x[1].get('perms') or [])}
                elif ro=='client':
                    c=doc(x);un=UN.get(u,'')
                    if c and c.get('tgu','')!=un:c['tgu']=un;save(x,'client',c);db.commit()
                    r=mine(x)
                else:r={'role':ro,**contact_data(cfg())}
            return s.send(200,r)
        if p.startswith('/api/qr/'):
            u=s.user()
            if u is None:return s.send(403,{})
            with L:
                ro,x=role(u);q=ID.fullmatch(p[8:]) and doc(p[8:])
                if not q or 'payload' not in q:return s.send(404,{})
                r=doc(q['rent']) or {}
                if ro=='client' and r.get('client')!=x:return s.send(403,{})
                if ro=='admin' and 'pay_qr' not in admin_permissions(x[1].get('perms') or []):return s.send(403,{})
                if ro not in('owner','admin','client'):return s.send(403,{})
                out={k:q.get(k) for k in('amt','n','pen','payload','img','status','result','date')}
                if out['status']=='open' and not qr_available(r,q,today()):out=dict(out,status='void',payload=None,img=None)
                if ro=='client':out['payment']=client_payment_view(p[8:],q,r)
                return s.send(200,out)
        if p.startswith('/img/'):
            t=time.time()
            with L:
                for a in [a for a,(e,_) in IMG.items() if e<t]:IMG.pop(a,None)
                x=IMG.get(p[5:])
            if not x:return s.send(404,b'')
            disposition='inline' if s.path.partition('?')[2]=='view=1' else 'attachment'
            return s.send(200,x[1],'image/png',{
                'Content-Disposition':f'{disposition}; filename="qr-oplata.png"',
                'Access-Control-Allow-Origin':'https://web.telegram.org',
                'Access-Control-Expose-Headers':'Content-Disposition',
                'Cache-Control':'no-store',
            })
        if p.startswith('/dl/'):return send_backup(s,p[4:])
        f={'/':'index.html'}.get(p)
        if not f:return s.send(404,b'')
        s.send(200,(STATIC_DIR/f).read_bytes(),'text/html; charset=utf-8',{'Cache-Control':'no-cache'})
    def do_HEAD(s):
        p=s.path.split('?')[0]
        if p in (PRIVACY_PATH,INFO_PATH) or p in RENTAL_DOCUMENTS or p.startswith('/img/'):return s.do_GET()
        if p.startswith('/dl/'):return send_backup(s,p[4:],metadata_only=True)
        return s.send(404,b'')
    def do_POST(s):
        p=s.path.split('?')[0]
        try:n=int(s.headers.get('Content-Length',0))
        except (TypeError,ValueError):return s.send(400,{})
        if n<0:return s.send(400,{})
        if p.startswith('/hook/tochka/'):
            # Точка сообщает о входящем платеже. Тело не проверяем, а сразу сверяем статусы открытых QR через API.
            with L:tc=(cfg().get('tochka') or {}).get('hook')
            if not tc or not hmac.compare_digest(p[13:],tc):return s.send(404,b'')
            if n>100000:return s.send(413,{})
            s.rfile.read(n);threading.Thread(target=poll,daemon=True).start();return s.send(200,{})
        u=s.user()
        if u is None:return s.send(403,{})
        if n>(40000000 if p=='/api/restore' and u==OWNER else 200000):return s.send(413,{})
        try:b=json.loads(s.rfile.read(n))
        except Exception:return s.send(400,{})
        if not isinstance(b,dict):return s.send(400,{})
        t=time.time()
        if p=='/api/payment-check':
            qid=b.get('id')
            with L:
                ro,cid=role(u)
                entry=row(qid) if isinstance(qid,str) and ID.fullmatch(qid) else None
                q=entry[1] if entry and entry[0]=='qr' else None
                r=doc(q['rent']) if q else None
                if ro!='client' or not r or r.get('client')!=cid:return s.send(403,{})
                for key in [key for key,at in CLIENT_PAYMENT_CHECKS.items() if at<=t]:
                    CLIENT_PAYMENT_CHECKS.pop(key,None)
                check=q['status'] in ('open','void') and q.get('provider')=='acquiring' and not q.get('checked') and cid not in CLIENT_PAYMENT_CHECKS
                if check:CLIENT_PAYMENT_CHECKS[cid]=t+12
            if check:poll(qid)
            with L:
                if role(u)!=('client',cid):return s.send(403,{})
                return s.send(200,mine(cid),x={'Cache-Control':'no-store'})
        if p=='/api/tochka/customers':
            if u!=OWNER:return s.send(403,{})
            try:customers=tochka_customers()
            except Bad as e:return s.send(400,{'err':str(e)})
            return s.send(200,{'customers':customers},x={'Cache-Control':'no-store'})
        if p=='/api/qrimg':
            # картинка QR, нарисованная в приложении: храним 10 минут, чтобы Telegram мог её скачать
            import base64
            with L:ro_,admin=role(u)
            if ro_ not in('owner','admin','client'):return s.send(403,{})
            if ro_=='admin' and 'pay_qr' not in admin_permissions(admin[1].get('perms') or []):return s.send(403,{})
            try:png=base64.b64decode(str(b.get('png','')).split(',')[-1],validate=True)
            except Exception:return s.send(400,{})
            if not png.startswith(b'\x89PNG') or len(png)>400000:return s.send(400,{})
            k=secrets.token_urlsafe(16)
            with L:
                if len(IMG)>200:IMG.clear()
                IMG[k]=(t+600,png)
            return s.send(200,{'url':'/img/'+k})
        if u==OWNER and p=='/api/dl':
            token=secrets.token_urlsafe(16)
            filename=f'arenda-{now():%Y-%m-%d-%H%M}.json'
            with L:
                prune_download_links(t)
                DL[token]=(t+TTL,filename)
            return s.send(200,{'url':'/dl/'+token,'filename':filename,'expires_in':TTL},x={'Cache-Control':'no-store'})
        if u==OWNER and p=='/api/restore':
            c,r=restore(b);return s.send(c,{'docs':r} if c==200 else {'err':r})
        with L:
            ro,x=role(u)
            try:
                if ro in('owner','admin') and p=='/api/act':
                    P=set(admin_permissions(x[1].get('perms') or [])) if ro=='admin' else set(PERMS)
                    by='Вы' if ro=='owner' else str(x[1].get('name',''))[:40]
                    r=act(str(b.get('a','')),b,ro,P,by);db.commit();return s.send(200,r)
                if ro=='owner' and p=='/api/mockpay' and MOCK:
                    i,q=get('qr',b.get('qr'));on_paid(i,q);db.commit();return s.send(200,{})
                if ro in('owner','admin') and p in('/api/invite','/api/unbind'):
                    c=str(b.get('client',''));adm=c.startswith('adm:')
                    a=ID.fullmatch(c[4:] if adm else c) and row(c[4:] if adm else c)
                    if adm and (ro!='owner' or not a or a[0]!='admin'):return s.send(403,{})
                    if not adm and ((ro=='admin' and 'client_access' not in admin_permissions(x[1].get('perms') or [])) or not a or a[0]!='client'):return s.send(403,{})
                    actor='Вы' if ro=='owner' else str(x[1].get('name',''))[:40]
                    audit_id=c[4:] if adm else c
                    target={'name':a[1].get('name',''),'target':'admin' if adm else 'client'}
                    if p=='/api/invite':
                        if (adm and a[1].get('disabled')) or (not adm and a[1].get('arch')):
                            raise Bad('Сначала восстановите доступ к карточке')
                        if not botname():return s.send(500,{'err':'Бот недоступен'})
                        q=bool(b.get('qr'));k=('qq'+secrets.token_hex(12)) if q else secrets.token_urlsafe(9)
                        db.execute('insert into inv values(?,?,?)',(k,c,t+(600 if q else 7*86400)))
                        write_log('invite',actor,audit_id,new={**target,'method':'qr' if q else 'link'});db.commit()
                        return s.send(200,{'tok':k,'bot':BOT[0]})
                    if adm:a[1]['tg']=None;save(c[4:],'admin',a[1])
                    else:db.execute('delete from bind where client=?',(c,))
                    db.execute('delete from inv where client=?',(c,))
                    write_log('unbind',actor,audit_id,new=target);db.commit();return s.send(200,{})
                if ro=='new' and p=='/api/claim':
                    TRY[u]=[q for q in TRY.get(u,[]) if q>t-3600]
                    if len(TRY[u])>=5:return s.send(429,{})
                    TRY[u].append(t)
                    tk=str(b.get('tok'));i=db.execute('select client from inv where tok=? and exp>?',(tk,t)).fetchone();tgt=i and i[0]
                    isq=tk.startswith('qq') and len(tk)==26;ph=digits(b.get('phone'))
                    if tgt and tgt.startswith('adm:'):
                        a=row(tgt[4:]);c=a and a[0]=='admin' and not a[1].get('disabled') and a[1]
                        if c and (isq or (ph and digits(c.get('phone'))==ph)):
                            c['tg']=u;c['tgu']=UN.get(u,'');save(tgt[4:],'admin',c);db.execute('delete from inv where tok=?',(tk,))
                            write_log('login',c.get('name',''),tgt[4:],new={'name':c.get('name',''),'target':'admin','method':'qr' if isq else 'link'});db.commit()
                            say(f"Администратор {c.get('name')} вошёл в приложение аренды.");return s.send(200,{})
                    else:
                        target=tgt and row(tgt)
                        c=target and target[0]=='client' and target[1]
                        if c and not c.get('arch') and not c.get('purged') and (isq or (ph and digits(c.get('phone'))==ph)):
                            c['tgu']=UN.get(u,'');save(tgt,'client',c)
                            db.execute('insert or replace into bind values(?,?)',(u,tgt));db.execute('delete from inv where tok=?',(tk,))
                            write_log('login','клиент',tgt,new={'name':c.get('name',''),'target':'client','method':'qr' if isq else 'link'});db.commit()
                            say(f"Клиент {c.get('name')} вошёл в приложение аренды.");return s.send(200,{})
                    if len(TRY[u])==3:say(f'Неудачные попытки входа (Telegram ID {u}).')
                    return s.send(403,{})
                if ro=='client' and p=='/api/c':
                    r=client_act(x,b);db.commit();return s.send(200,r)
            except Dup as e:
                db.rollback();j,nm,ar=e.args;return s.send(409,{'err':f'Клиент с этим номером уже есть: {nm}'+(' (в архиве)' if ar else ''),'dup':j,'arch':ar})
            except Bad as e:
                db.rollback();return s.send(400,{'err':str(e)})
            except PermissionError:
                db.rollback();return s.send(403,{'err':'Нет прав'})
            except Exception as e:
                db.rollback();print('act',repr(e));return s.send(500,{'err':'Ошибка сервера'})
        return s.send(403,{})
# ---------- расписание ----------
def morning(t):
    """10:00: сводка вам и напоминания клиентам (накануне и в день оплаты). Только если включено в Настройках."""
    out=[]
    with L:
        cf=cfg()
        def once(k):
            if db.execute('select 1 from ntf where k=?',(k,)).fetchone():return False
            db.execute('insert into ntf values(?)',(k,));return True
        rs=[(i,r,rstate(r,t)) for i,r in kind('rent') if r.get('status')=='active' and not r.get('waiting') and not pending_rental_pause(r,t)]
        if cf['nown'] and once(f'{t}:daily'):
            late=sum(1 for _,_,s in rs if s['late']>0);due=sum(1 for _,_,s in rs if s['left']==0)
            out.append((OWNER,f'Сегодня платят: {due}. Просрочено: {late}.'))
        if cf['ncli']:
            for i,r,s in rs:
                if not s['term_blocked'] and s['left'] in(0,1) and once(f"{t}:rem:{i}:{s['next']}"):
                    amount=term_quote(r,1,on=t)['amt']
                    m=(f"Напоминание: завтра, {dm(s['next'])}, оплата аренды {rub(amount)}." if s['left'] else f"Сегодня день оплаты аренды: {rub(amount)}.")
                    for (g,) in db.execute('select tg from bind where client=?',(r['client'],)).fetchall():out.append((g,m))
        db.execute('delete from ntf where k<?',(str(t-dt.timedelta(days=60)),));db.commit()
    for c,x in out:push(c,x)
def job():
    last=None;lp=0
    while 1:
        n=now();key=(n.date(),n.hour)
        if key!=last and n.hour in(3,10):
            last=key
            try:
                if n.hour==3:
                    with L:
                        snap('app')
                        try:autoarch(n.date());db.commit()
                        except Exception as e:print('autoarch',e);db.rollback()
                else:morning(n.date())
            except Exception as e:print(e)
        if time.time()-lp>150:
            lp=time.time()
            try:poll()
            except Exception as e:print('poll',e)
        time.sleep(20)
def migrate(commit=True):
    """Перенесённые аренды: день оплаты = дата окончания в старом сервисе (новый период начинается на день позже).
    Настройки: неустойка 5% с 3-го дня, если льгота ещё не задана."""
    with L:
        for i,q in kind('req'):
            if q.get('status')=='pending':
                put(i,'req',{**q,'status':'no'},'req','',q)
        for i,r in kind('rent'):
            if r.get('imported') and not r.get('m1'):
                o=dict(r);r['m1']=1
                if r.get('status')=='active':r['shift']=r.get('shift',0)+1
                put(i,'rent',r,'migrate','',o)
        for i,a in kind('admin'):
            if not a.get('m2'):
                p=a.get('perms') or []
                if 'pay' in p:p=p+[x for x in('partial','bill') if x not in p]
                if 'defer' in p and 'pen' not in p:p=p+['pen']
                a['perms']=admin_permissions(p);a['m2']=1;save(i,'admin',a)
        c=doc('cfg')
        if c is not None and 'grace' not in c:c['grace']=2;c['pen']=5;save('cfg','cfg',c)
        if commit:db.commit()
migrate()
if __name__=='__main__':
    threading.Thread(target=job,daemon=True).start()
    threading.Thread(target=botname,daemon=True).start()
    if os.environ.get('BOT_INFO_POLL','1')=='1':
        threading.Thread(target=bot_info_job,daemon=True).start()
    ThreadingHTTPServer(('',int(os.environ.get('PORT','8080'))),H).serve_forever()
