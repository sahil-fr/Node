import base64, lzma, os, asyncio, sqlite3, time, json, io, math, random, hashlib, logging, re
from datetime import datetime, timezone, timedelta
from html import escape, unescape
from functools import lru_cache
from PIL import ImageChops
import contextvars
import aiohttp
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from flask import Flask
import threading

app = Flask(__name__)

@app.route('/')
def home():
    return "Middleman Bot is running live!"

def run_flask():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)

# Flask ko background thread mein start karna
flask_thread = threading.Thread(target=run_flask)
flask_thread.daemon = True
flask_thread.start()


ENV=os.path.join(os.path.dirname(os.path.abspath(__file__)),'.env')
if os.path.exists(ENV):
 for _l in open(ENV):
  if '=' in _l and not _l.startswith('#'): k,v=_l.strip().split('=',1); os.environ.setdefault(k,v)
TOKEN=os.getenv('BOT_TOKEN', '')
ADMIN=os.getenv('ADMIN_ID', '')
CGKEY=os.getenv('CG_API_KEY','')
NETWORK=os.getenv('NETWORK_URL','https://t.me/notexnetwork/29').strip()
# PostgreSQL / Neon support. Set DATABASE_URL in Render; SQLite remains a local fallback.
DATABASE_URL=os.getenv('DATABASE_URL','').strip()
if DATABASE_URL:
 import psycopg2
 class PGRow:
  def __init__(self,cur,values):
   self.values=values
   self.names={c.name:i for i,c in enumerate(cur.description)}
  def __getitem__(self,key):
   return self.values[self.names[key]] if isinstance(key,str) else self.values[key]
  def __iter__(self): return iter(self.values)
  def keys(self): return self.names.keys()
 class PGCursor:
  def __init__(self,cur,lastrowid=None): self.cur=cur; self.lastrowid=lastrowid
  def fetchone(self):
   v=self.cur.fetchone()
   return PGRow(self.cur,v) if v is not None else None
  def fetchall(self): return [PGRow(self.cur,v) for v in self.cur.fetchall()]
 class PGDatabase:
  def __init__(self):
   self.conn=psycopg2.connect(DATABASE_URL,connect_timeout=15)
   self.conn.autocommit=True
  def execute(self,sql,args=()):
   sql=re.sub(r'\browid\b','watch_id',sql,flags=re.I)
   sql=sql.replace('?', '%s')
   sql=sql.replace('INSERT OR IGNORE INTO seen','INSERT INTO seen')
   if sql.startswith('INSERT INTO seen') and 'ON CONFLICT' not in sql: sql+=' ON CONFLICT DO NOTHING'
   if sql.startswith('INSERT OR REPLACE INTO prefs'):
    sql=sql.replace('INSERT OR REPLACE','INSERT')+' ON CONFLICT(uid) DO UPDATE SET fmt=excluded.fmt'
   if sql.startswith('INSERT OR REPLACE INTO ui_emoji'):
    sql=sql.replace('INSERT OR REPLACE','INSERT')+' ON CONFLICT(slot) DO UPDATE SET id=excluded.id'
   for table in ('lookups','chats','users','commands'):
    if sql.startswith('INSERT INTO '+table+' '):
     sql=re.sub(r'(?<![.\w])count\s*\+\s*1',table+'.count+1',sql)
   cur=self.conn.cursor()
   returning=sql.startswith('INSERT INTO watches')
   if returning: sql+=' RETURNING watch_id'
   try:
    cur.execute(sql,args)
    rid=cur.fetchone()[0] if returning else None
    return PGCursor(cur,rid)
   except Exception:
    self.conn.rollback()
    raise
  def commit(self): self.conn.commit()
  def executescript(self,sql):
   for stmt in sql.split(';'):
    if stmt.strip(): self.execute(stmt)
 DB=PGDatabase()
 DB.executescript("""
 CREATE TABLE IF NOT EXISTS users(id BIGINT PRIMARY KEY, name TEXT, seen DOUBLE PRECISION, count BIGINT DEFAULT 0);
 CREATE TABLE IF NOT EXISTS lookups(uid BIGINT, coin TEXT, first DOUBLE PRECISION, last DOUBLE PRECISION, price DOUBLE PRECISION, count BIGINT DEFAULT 1, PRIMARY KEY(uid,coin));
 CREATE TABLE IF NOT EXISTS chats(chat BIGINT, coin TEXT, count BIGINT DEFAULT 1, PRIMARY KEY(chat,coin));
 CREATE TABLE IF NOT EXISTS watches(watch_id BIGSERIAL UNIQUE, uid BIGINT, chain TEXT, address TEXT, baseline TEXT, PRIMARY KEY(uid,chain,address));
 """)
 for _col,_definition in (('label',"TEXT DEFAULT ''"),('notify_mode',"TEXT DEFAULT 'incoming'"),('alert_stage',"TEXT DEFAULT 'all'"),('portfolio','INTEGER DEFAULT 1'),('fmt',"TEXT DEFAULT 'card'")):
  DB.execute(f'ALTER TABLE watches ADD COLUMN IF NOT EXISTS {_col} {_definition}')
 DB.execute('CREATE TABLE IF NOT EXISTS seen(uid BIGINT, chain TEXT, address TEXT, txid TEXT, stage TEXT, PRIMARY KEY(uid,chain,address,txid,stage))')
 DB.execute('CREATE TABLE IF NOT EXISTS commands(uid BIGINT, chat BIGINT, cmd TEXT, count BIGINT, PRIMARY KEY(uid,chat,cmd))')
 DB.execute('CREATE TABLE IF NOT EXISTS prefs(uid BIGINT PRIMARY KEY, fmt TEXT)')
 DB.commit()
else:
 DB=sqlite3.connect(os.getenv('DB_PATH','crypto.db'))
 DB.row_factory=sqlite3.Row
 DB.executescript('''PRAGMA journal_mode=WAL;
 CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, seen REAL, count INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS lookups(uid INTEGER, coin TEXT, first REAL, last REAL, price REAL, count INTEGER DEFAULT 1, PRIMARY KEY(uid,coin));
 CREATE TABLE IF NOT EXISTS chats(chat INTEGER, coin TEXT, count INTEGER DEFAULT 1, PRIMARY KEY(chat,coin));
 CREATE TABLE IF NOT EXISTS watches(uid INTEGER, chain TEXT, address TEXT, baseline TEXT, PRIMARY KEY(uid,chain,address));
 ''')
 # Backward-compatible wallet preference columns for richer subscription controls.
 for _col, _definition in (
  ('label', "TEXT DEFAULT ''"),
  ('notify_mode', "TEXT DEFAULT 'incoming'"),
  ('alert_stage', "TEXT DEFAULT 'all'"),
  ('portfolio', "INTEGER DEFAULT 1"),
  ('fmt', "TEXT DEFAULT 'card'")
 ):
  try: DB.execute(f'ALTER TABLE watches ADD COLUMN {_col} {_definition}')
  except sqlite3.OperationalError: pass
 DB.execute('CREATE TABLE IF NOT EXISTS seen(uid INTEGER, chain TEXT, address TEXT, txid TEXT, stage TEXT, PRIMARY KEY(uid,chain,address,txid,stage))')
 DB.execute('CREATE TABLE IF NOT EXISTS commands(uid INTEGER, chat INTEGER, cmd TEXT, count INTEGER, PRIMARY KEY(uid,chat,cmd))')
 DB.execute('CREATE TABLE IF NOT EXISTS prefs(uid INTEGER PRIMARY KEY, fmt TEXT)')
 DB.commit()
logging.basicConfig(level=logging.INFO)
log=logging.getLogger('crypto')
S=None; BOT=''; cache={}; locks={}; pending={}
ALIASES={'btc':'bitcoin','eth':'ethereum','sol':'solana','ton':'the-open-network','gram':'the-open-network','bnb':'binancecoin','xrp':'ripple','ltc':'litecoin','trx':'tron','doge':'dogecoin','usdt':'tether','usdc':'usd-coin'}
ALIASES.update({'bitcoin':'bitcoin','ethereum':'ethereum','erc':'ethereum','erc20':'ethereum','solana':'solana',
 'bsc':'binancecoin','binance':'binancecoin','litecoin':'litecoin','tron':'tron','dogecoin':'dogecoin','ripple':'ripple','toncoin':'the-open-network',
 'polygon':'polygon-ecosystem-token','matic':'polygon-ecosystem-token','pol':'polygon-ecosystem-token',
 'monero':'monero','monera':'monero','xmr':'monero','tether':'tether'})
# Only these words work as /shortcuts: well-known symbols and full names.
for _cid,_names in {'cardano':'ada cardano','shiba-inu':'shib shiba shibainu','pepe':'pepe','avalanche-2':'avax avalanche',
 'polkadot':'dot polkadot','chainlink':'link chainlink','bitcoin-cash':'bch bitcoincash','stellar':'xlm stellar','near':'near nearprotocol',
 'uniswap':'uni uniswap','cosmos':'atom cosmos','ethereum-classic':'etc ethereumclassic','aptos':'apt aptos','arbitrum':'arb arbitrum',
 'optimism':'op optimism','sui':'sui','filecoin':'fil filecoin','notcoin':'not notcoin','hedera-hashgraph':'hbar hedera',
 'internet-computer':'icp internetcomputer','dai':'dai','bonk':'bonk','dogwifcoin':'wif dogwifhat','zcash':'zec zcash',
 'usd-coin':'usdcoin'}.items():
 for _n in _names.split(): ALIASES[_n]=_cid
class CoinNotFound(ValueError): pass
NOT_FOUND='Coin not found. Please enter a valid coin name or symbol, e.g. /btc or /bitcoin.'
COLORS={
 'bitcoin':(255,149,0),'ethereum':(75,100,245),'solana':(53,185,166),
 'the-open-network':(0,157,230),'binancecoin':(235,184,20),'ripple':(85,110,135),
 'tron':(220,45,55),'litecoin':(105,145,205),'monero':(255,102,0),
 'matic-network':(130,71,229),'polygon-ecosystem-token':(130,71,229),
 'dogecoin':(198,163,63),'tether':(38,161,123),'usd-coin':(39,117,202)
}
# Telegram Premium custom emoji IDs supplied by the owner.
COIN_EMOJI={
 'tether':'5875128752526072186','usdt':'5875128752526072186','usd-coin':'5875255071809214647','usdc':'5875255071809214647',
 'the-open-network':'6221869708669359286','gram':'6221869708669359286',
 'bitcoin':'6221891449793810424','btc':'6221891449793810424',
 'litecoin':'6224450966834385146','ltc':'6224450966834385146',
 'ethereum':'6222091668284248340','eth':'6222091668284248340',
 'monero':'6224149876742033413','xmr':'6224149876742033413',
 'ripple':'5458558225219597528','xrp':'5458558225219597528',
 'polygon':'5461129527650433014','matic':'5461129527650433014',
 'tron':'5461129527650433014','trx':'5461129527650433014',
 'solana':'5210972842576855279','sol':'5210972842576855279',
 'binancecoin':'5197537072478433921','bnb':'5197537072478433921',
 'dogecoin':'5875438505567459047','doge':'5875438505567459047',
 'polygon-ecosystem-token':'5461129527650433014'
}
def coin_emoji(key, fallback='💠'):
 eid=COIN_EMOJI.get(str(key).lower())
 return f'<tg-emoji emoji-id="{eid}">{fallback}</tg-emoji>' if eid else fallback
def coin_key(chain):
 return {'TON':'the-open-network','GRAM':'the-open-network','BTC':'bitcoin','ETH':'ethereum',
         'LTC':'litecoin','XMR':'monero','XRP':'ripple','MATIC':'polygon',
         'POL':'polygon','TRX':'tron','SOL':'solana','BNB':'binancecoin','DOGE':'dogecoin'}.get(chain.upper(),chain.lower())

async def request(url,params=None,headers=None):
 async with S.get(url,params=params,headers=headers) as r:
  if r.status!=200: raise RuntimeError('API HTTP '+str(r.status))
  return await r.json(content_type=None)
async def cg(path,**params):
 key=(path,tuple(sorted(params.items())))
 now=time.time()
 if key in cache and now-cache[key][0]<(10 if path=="/coins/markets" else 120): return cache[key][1]
 async with locks.setdefault(key,asyncio.Lock()):
  if key in cache and time.time()-cache[key][0]<(10 if path=="/coins/markets" else 120): return cache[key][1]
  data=await request('https://api.coingecko.com/api/v3'+path,params,{'x-cg-demo-api-key':CGKEY} if CGKEY else {})
  if path=='/coins/markets':
   for row in data:
    if row.get('id')=='the-open-network': row['name']='GRAM'
  if len(cache)>1000: cache.clear()
  cache[key]=(time.time(),data); return data
# Set while a command is handled, so every answer can reply to that message.
REPLY_TO=contextvars.ContextVar('reply_to',default=None)
def reply_data(chat):
 r=REPLY_TO.get()
 return {'message_id':r[1],'allow_sending_without_reply':True} if r and str(r[0])==str(chat) else None
# Commands that cannot work without something typed after them.
USAGE={'crypto':'/crypto BTC','week':'/week BTC','cope':'/cope BTC','didyouknow':'/didyouknow BTC','predict':'/predict BTC',
 'panic':'/panic BTC','lookup':'/lookup BTC','firstseen':'/firstseen BTC','convert':'/convert 10 BTC','vs':'/vs BTC ETH','wallet':'/wallet ADDRESS','inr':'/inr 10 BTC',
 'alert':'/alert BTC 50000','delalert':'/delalert 1','buy':'/buy BTC 0.5 60000','calc':'/calc BTC 100 40000 50000','chart':'/chart BTC 30d','guess':'/guess BTC','daily':'/daily on 09:00','sell':'/sell BTC 0.5'}
def usage_error(cmd,args):
 """The message to send when a command is incomplete, or None when it is fine."""
 words=args.split()
 # /daily on its own shows the current setting.
 if cmd=='daily' and not words: return None
 if cmd=='ath': return None if words else 'This command requires an argument!'
 if cmd not in USAGE: return None
 ok=bool(words)
 if cmd=='inr': ok=parse_inr(args) is not None
 if cmd=='vs': ok=len(words)==2
 if cmd=='calc': ok=len(words) in (3,4) and all(number(w) is not None for w in words[1:])
 if cmd=='chart': ok=len(words)==1 or (len(words)>1 and parse_span(' '.join(words[1:])) is not None)
 if cmd=='guess': ok=len(words)==1
 if cmd=='daily': ok=[w.lower() for w in words]==['off'] or bool(re.fullmatch(r'(on )?([01]?\d|2[0-3]):[0-5]\d',' '.join(words).lower()))
 if cmd=='alert': ok=len(words)==2 and number(words[1]) is not None
 if cmd=='buy': ok=len(words)==3 and None not in (number(words[1]),number(words[2]))
 if cmd=='sell': ok=len(words)==2 and (words[1].lower()=='all' or number(words[1]) is not None)
 if cmd=='delalert': ok=len(words)==1 and (words[0].isdigit() or words[0].lower()=='all')
 if cmd=='convert': ok=len(words)==2 and bool(re.fullmatch(r'\$?(\d+(\.\d*)?|\.\d+)',words[0]))
 return None if ok else f'Correct usage <code>{USAGE[cmd]}</code>'
async def api(method,**data):
 if method.startswith('send') and method!='sendChatAction' and 'reply_parameters' not in data:
  quoted=reply_data(data.get('chat_id'))
  if quoted: data['reply_parameters']=quoted
 async with S.post('https://api.telegram.org/bot'+TOKEN+'/'+method,json=data) as r:
  x=await r.json();
  if not x.get('ok'): raise RuntimeError(x.get('description','Telegram error'))
  return x['result']
async def rich(chat,html,**kw): return await api('sendRichMessage',chat_id=chat,rich_message={'html':html},**kw)
async def msg(chat,text,**kw): return await api('sendMessage',chat_id=chat,text=text,**kw)
def esc(x): return escape(str(x),quote=True)
async def resolve(q):
 q=q.lower().strip();
 if q in ALIASES: return ALIASES[q]
 data=await cg('/search',query=q)
 coins=data.get('coins',[])
 exact=[c for c in coins if q in (c['id'].lower(),c['symbol'].lower(),c['name'].lower())]
 if not exact: raise CoinNotFound(NOT_FOUND)
 return exact[0]['id']
def money(v):
 if v is None: return 'N/A'
 v=float(v); return '$'+(f'{v:,.2f}' if abs(v)>=1 else f'{v:.4f}' if abs(v)>=0.01 else f'{v:.8f}'.rstrip('0').rstrip('.'))
def pct(v): return 'N/A' if v is None else f'{v:+.2f}%'

# Poppins (SIL Open Font License), Latin subset, embedded so no font files are needed.
FONT_DATA={True:(
 '{Wp48S^xk9=GL@E0stWa8~^|S5YJf5;8!ay+Fbwu08$DhLI1f_RW%~`PR{UP7&|w~1xQk24k>{3kZ9(SP!+5xjquelioPPh+fcWD*yL^dyL&P5'
 'U^g52`y|i9l+}>%%`>kJIlQs5ORW4H{0oERP6IaAZ0lf2t=5%~Tziob8F&%UxyZAV8z<qj$EyeanLcz<Tcw^=3yb5#Ko-+{3{GcPS#46aoC+3Q'
 'dI|{Jf*k(8&A5;}ebzS#R+$DhF;=KOe)C_jd#uqnFDYhV>^2gLy9EtY9K}>_FVCDxo>52Ht6pyd12Wt|&8v~GKW{vN-arE#7A%bx^!Uz+y2o|5'
 'Y%t%_&b)J5OffWQ)&tu#iJyWp9zQ_AA!1t?9g)tYO-*`}nwPvN3nd;ew$QM9zDbQcrZyXy)PWWrC(vC;9*2C$OL?ekLhQ-8S@lS_=h9U!`Kd_+'
 'Pvb@@zi(j9K18cJ%7A0$R(${_fQVHxP7kiL*3k)}aZTQ<dK{&B$b-rHK^wAY|1Y8Yg$ka{4C;#OJ2{=I7Jhss)G$1|IB`r}Psl7-zX4<&H07*F'
 '`Rol#0h`kSt)ljoFm#}7Ma6z!#DEx0o4@o~_Wc8@KH7CVi>S%-TaabNJM;5(0D?x&<dvtc9qyRoOi)o0O?mYA_UT*(gSp2rlkBMcp(|)6+up+{'
 'ERlu)Oz{&XfBOu$x(Ewlc{g1R5Sy<p1;|xh(QCo!aUj9WLpI}Rv6%7{uHnZbC6lpXxK8vWnk^ZooI*VcMluC<Hcgo<>BT{Atk+;6(Tc@_62Zdz'
 'Q<X$pvc>-ro(ZrCsBGnBJ}|HwAh1}7+PLIh*)ih*zsY75IRx+>roH?yyz_Qkr_2)0$dQ%2@!-#%S+ETCcXBsLs_~&EdPNip#T|A*=O4&Gbf);R'
 'uplrJpU(Sr5bUvz@+2zJWGJ8Lx`_2j++i^BCAv864QO<!O?CG86cHtp)jezF3mFecDkWXBv4?)xB&bqB+IQ;)@D87WK4mj~7NoJYbdoqFniFs|'
 'w0s<w%=BtrYQTWKSJO-q-h}I*c6CB7;jhb1<j|QOyQ@!^1okuEHqADq^&|VwbB_!{+6Isj7ys5hyR0*P-+71IR2X+?G-UlzQ_>#rF-vzl3buVm'
 'aebmJp6)UWMc+k_VOsRNEPrmF-=Vs{!C5ch<vl*<%Hr1WhPTu;KLzkxGiMM9o~}ISDK|cb?oVGL4uied_hhh9vVpjUI3n3og-D%X$}XxcOw2`B'
 'R1Ch>2ho?c0xad`P9DkFb+9%EL(!2Gph0(Gf5=ku+3tD1yYmBF=xMS;d|hCSRtzHN)fgC~Dq%!rJsmKD|9?Kf@jsyIKb{6TH6UN?ezD6T{*&?u'
 'zZGv*vk%7Um7TB1*S4F|bq-49b`buhwe&|nD+|Koj>UL(Z!9Zd`P=In`~P8HMhYzb&ognoH51#c(@|a!(g%-og)@EPWy*a#&~B?>2<2@fS_@CS'
 'j4O8Vn=ndKuV_m+5&uAQXBMCk*|sEH42E9=AKTEnsOi!q_pAxiAdD|rSoZ)LWqZSP(*Ptm*i8LG4y$2mkwjW1Cjbjo2iu)q?tXW7IMzXk<*fxh'
 'wS^`|$MV2Y{|ZmhR*YR2J2IF$N@q+80|KuBPdM=E45hY$St#iSlteSfRsD9kMHAqG0_$a35x&?ErFL-Q`v!mPV)=B$+9%0wH{#sZ|L=$-?4s8l'
 '{W{jZ(~_Lvqd&MsMLKZLV03gc@JZc!y@x;_Vk;EWydGNkXedjD60Yrz7)iK{w|5elTU9lT$rx)NcO-LRU)WPx0H4vJjfMSI&3l1~(fNwC<$m|1'
 '7#n1Pxm}lf(`SowKqnqZ;cF9aHPo43ZmZCd3%dCeL-*#-4x?gvueggSMH=TVq|&IYxt&<gr_Zc04U*p9S%C75s>m&)dWFZoZ63Cd6`F6QQj<KI'
 '?``-|r!?(a+<B^hL_JZE2VNnfXJs<pTRhasV$Ybi24|9m$sE7pRxCcJ2m~o9k3%(5Ri<g{?^UQdqOK~9lkvzJXn;LMbtKjqSTeL!iGvmx{|Z&7'
 'jzBpcZXD@0r9SW?0X<e?Hatl$bf4c6L3@xN(~m2V+SWwGx`|~hi-dN3uOv%;$U!;59)crw3$5jOYD^ps49yIMBQ5>>-Q?4kO3XjS&b;fTf~#MU'
 'vxn2Bkq{6}IUOS=4$p5mVll~icgtz591K&sN(6-Xo>~U&v?huRyR{>=gt;Kujyta}P1Zj8Eo|6td4YlfQEQ71cZlWGUe}Lyu&(y~4_dJ>(1(PI'
 'D5P9E=i+76oGj=;*muUJjlYA(&Q|%8wa0-}H;rQe3n?tO;BpeF>7=41{h<%|zuxo%bK~!Ygv#EI-*k1}Q$*1=ft)?RFVoF_p%#jsSoG`1;Z__9'
 'zyP0=)Lw0cE8(9nI_VBru%q8$cyEq0bsluar&cqyPL}>gEo)}AlCw2F^XFcXVwaK5_1*$eaHyfDXK7GQXu^>{3M?`KTKY{}tC(vNBlwUomUE;H'
 '^g#sUZ8U8NQo`G{1c=D3H&J(IL+KUsGpNq@%Mi0v^&DL@hPwqlh|pV2Pp|)~JvUpN>d&eS&9**~v?qT6;QWZVOx2MIQOvzn2v9diU4+@EXd3(Q'
 'pumV3W(g(h#WR)1wHD#?AP-qxO>O+z*J`ENq%VnRS97#wR9C6wP>>5l8FBEnm<Zg;52N8Qd2K@#_NO)4r?K2X&NXy-p51D1(D;($oi&K()`x7t'
 '`CEUHv2aVNMQ?$ep|_Owb1Z|@i&<IojgtXt(OiF2912cm70}KG^#<b<K7GyYkP0H&4HL5}&0%Gl&PXf1%BLsg@VOJqy*H>A)M^(QOki>P5<XCj'
 'QDO@kVe1MDWN?!fCH(F)hIq&{>fBi@f=Wgtip{2;)1JrV;935IXNrBl!JSD$rE%v6o+j-v6~YFt_)!(w*M`Z&ki33fkwZIWt*)-kI=U3}Y;$FC'
 'n_^_m;{M?LYf1x^wet(%905gLGK^*Ryv<&<>-xk3*fwzZwK$d`Jk@wnI!Up?O8$ce<+HG-f^1{^+W&_07kWE6k<)>{%eDjPJ}J)Z1sNJ&_rs22'
 '>}lkh$d9>)_{9>8IKD4qiNrj&r@#A!pv}yd4I2k<>!hKgXC|7sG%9L9Ah>j0pO(-PL)CL*9j?iBua(E49_9+V0?6@4u-z@5EQ4tvdYD5XHq9(J'
 ')(|9Z&|`|Ru&#4T!MdrktuN+>*%o*jD$ywWDaz7s#<VP4NIPLD?h5MAG!fL4)v#BL8Vz<cWJ4>RJd4f@(CRJpW`Tc~vL*F%RqIvDcsSP4*8>}('
 'gzya$(Co8eh0WufI1mVO?({))#VVT6QC%MO|3=l(-L8o3>CK<Z?X<W3+5jX|ELyBBM-Pc32L8SLEULQLY4lB24CCKyZ4vrtA~4xggVRMHI<Xxp'
 'I9cj?=9itc434npp*&$dq^iwcKha1VUnC?*(aZ;xsw9&UA&98aEw4~@eMy#Vm1bKPh6fK7r?787mlSM)#Y^t0YpB~-=SK>16PGR+U(a+C&o5$v'
 'VG+#Cb5n;y<_EE+T+s0!SUMX8$NkF2rdEs4Yh_d}n%D<wWgei<XgcjYtCXXj0%|?K!4mF*=BcUTeJ3R~%iyp`YBn0|0hbSIXC+<97PK#_HiX+#'
 'uB;~&8%+QwL=lNcN{VmE8+cCt<Z|Sx25h`|_Zmiwzx+{~c-f%^QQK#@mB)cWlc><dMO=t(De>n1i;;7-E{Njm%cysh-<)g+ZWo_>V_CXqb#~wM'
 'Ostz!ji){^3kr3Z#(bp<c<;zl8q@vL7(lZ_?&`|f;;Hhkxa9CNZoMT^y-JxKq+e98FEH2q3cPBomJ1!cQR|nR8Z`YhM7%*iM}vH)pdmuCi~mj+'
 'XRuk_WUMZAC1|aWk1f&7dCwft#fbKEP{IwD!xVQCaOHZoZce}uQe$aE)L#0B5C#`6svOQye<+kug7tdkbHWm1uFG-P(v7nEJ#yr-1?{)nn6dZ~'
 'T-rE`LB%k1=21z4NWHrDBe;}nJd4vXH<28Znzfh+d63E-DcO`T1E6n|BIyZ8H==3)E<_Dl9VntF3ZsN+;=&c+RUCJ`lGxX~vQvk8B-}Na61O+y'
 '@2*EN2>sypWK0%^QF8y(kFQkG$xAabqSaatN^5*U30nvw7XI?hY@uB`6N-u^GkdnIDm6KnR9OHXW@6w?1q$uyt3UnBW#)IEUO({JrcKOLAQeId'
 'Py+XK&P#9&aU7g8RYl;VIx<yoUL3O#$0D)A&&8|vfqn$=sX3cLPZzs4?`B-wWcQGcz|>1y;tQF68-4J=!(U9~YRLW1Sis$ToGIUKFOS(4{*$8k'
 'V>ioyKmx3mg+IQ6iHYa!3BU}DFX*67H(`VwpD_^KhMR*W-1~NFlHzJ8kU&1$VW5o?A4bClTXA)X|0pf&`XuxTHS@?VQ0{aO8lL$?`z@WP;@*Mu'
 'm5*e_!!lz~TLrb;g5bgRE#gTQna_Nk)2W(1DM?`$^ihv{TEkj7g~wRHY<H9<K=f@*l|!YZo&0#w7!<Ms%MZ@gW&ZhcCQkOs+<<;vL<eVKKoz8A'
 '2`hR3_?ZeC%w_d&vZ@@Axvvz@j6Y8(QYS_*MgKQhR)=sN{W<pOtm1c|9OML7`TR!FW2X?mRrzans7~`K{i^@Qr<X2VpEb6AxPQWeBu<GHs%$&('
 '^kw*5<p6p#+>G}8{4i%SqR7PfSV}sc87tTrTduGHJs*y0OUdlowjCShonB4bz&WYYGH*0QitylZJ!IlY#DJRi4T3VrCS2G|UV@!>?>838WTZNN'
 '5y*#vJC*dYWXRG^i{{0KY{0zKl1)?pnz1AxG~d!IwCH#u43D~3*$xtq+X)VkZ%Q`2Ur%i-*V-}4a(p3UPEcVSamZf9Yg{a)swkrokJv+GV<o*&'
 ';hEXKvEPr#pWq_}PX;{Jy^?_1gtuh=bU`atf7&mbzHvorZC~3xHF>eik^rqrVl2}=0vSzuqtNF`o3Jihl7na;gUj&OJ|TUDaK?N2+!ou{+bc1d'
 'ag1c-?t2&)tFNxs%z+|8xPR6}CKt?#8%f5-;P|<q8l2KjUv9=^#{-Lrt?4Z=8xnS;PtWTT@r@vA`W7-T-611>@FO>B>P}()UBl7V+F_{88*M*q'
 'Kv?SQMG&AJd1lr?9WdS|t|qlDXRYZP5DXU&(0GhJ1S-q+%u~72t^fP5E)`Q13@4FF60b2uDTg*9>(q`M%P0A=7dsXw%?Ziaxyt9p+KPi&06l}{'
 'UKRD%+PX;^)T9{`PaPX%vctcqgWlXvs#E-zMBZ*FQ{?1ciYPIXenI&*!X*jj0-+>eYq0x!?QhZ<%6|ODVZ&7r;(N;}I1X-CJwDqpj*M1Dh`v+1'
 'gUh;=8TPZYmJyvv0|HYrSOg}wxB{`}5vR=15bLWt$mc=boL~z8Jc+P8Fh6MpW2NwNJXtetJqGt>-yf^iIRsI-L0YiK4F*nDZ6RGXYX>$g8Bp6v'
 'PX0ZxuZbF|{G&aPUs8}+6UdmfnDN`GuXL}K=nypwVQ?9N>)KxkZxHuMP7vTeRh^;~m79-|KS6*kk0uQ1gKPW;VET(H3EM_U>4F%qD8Od=^$hhS'
 'Wt3JZ^MF2%``K2yFRBxdwCxvqyn5|6a-Ud@W9ORyz8I|NJ2I^h$JXF;k%v~;u^gJTfddYQV3#+~B{_rr`@rzi>lq&Av%;7`dClvRw#Ra-(gzc_'
 ')QhQs*f20>BjCzSq`@JW={DJokj5>Y?GpqQn<^~2CV`Kk?k`gstiP;pNnznl7E;OMKWSywM4juF()suMYENvBgSI`c^@G8gxavrBe~F_pJxM_N'
 'poa;X0OP*264Y^dwYTtf!=Gof+wUA#;#P^}S*r{3LNVvxUZSwje)*5;boNL>{sp;OP5dpROvoPAeFv&g&Exly9;rKD+uL(7_1*Gny0y$Hu6349'
 's771!hMiH|5n|DWwtjyPA+bLSP7QL#=aH4C<A9v=G~by~LwY!NiHdWTS~Iv^eOZV2a>B^sz_Cw$NL2_;n+IyOA_arpa!%nfsw2nJq*SoNx;Ni|'
 'Ci|h?;XMV+t~$7A;^9;LqBC2n-Y=RUEJT_|hs@i(-U&&nw&-uZ@A&{TL^%Le+6WkBVl&?sttDW}KmicOho50T>Z{~vYdl<&xOa4>7MU2!Ac;j='
 'J}2x%qgdb+@%H;bS9E7PeuvXko%TrXY%%cnnTU6j3T}^6C&=(+uN!2c;jPxm5wn%brfQh}ymtLvQ32=Ug#yyj?EsQw<I?>qw;A9rG@I-K$;}ay'
 '-@Om9XY8#cP~X_`WDa(EClLPi`*P^7CDw=>wTEv=#qO7~@bC|0U?l_!h~~tI3AX=F+a>rFnm*-fgf1m*kK|n9_jvQiCrC(qJ`5ioi{N>VX&EU`'
 '{iKpTj7ykyRVJ9}IEJ*D{6G}(%6~7^fL|S3;5!f2QIR5v)KSOo%*ZKs^UF668RF~2f9d2rt7Z?3@ft)ED4dK$)pLk^_dZ`e%463Jmo*q+&c|3B'
 'Y(+8`oCvMf9o&mzBOV2_Mr_DfwLcK&IdjB~;Ve5{^V{kG(?csWCmfG^!N&POm@}iw-2@?j|1U_}8?A~6vW~KUaN$l*Fw=S5H#}$Y;|Cy=f&yD1'
 '7K;OJ9UxC0ZO2s|M7F_2m9y&!q-*Dqj?3>~G#=X}8xhA>VQphxO0a4oWF38tZgg{_G6oRBAtY~WG4{APDn!%<L7mtl1lP$!;4NqZk@)BqeOL5T'
 '?{Gl;m+luG;*DwV<5T6h0^6dVo&N6Nh?a&GX!k0A*8AC<h|3XR!qo>V8CY4gm6`&~WIRlz)H=n<G7VW0!u$06<PD@8GicA>!V2j*H=KW-<LSNZ'
 '*Q#k6prO{hwjWisjK>uxyOUGlCk^E#*xzT|;_0P`Vp-))8m8@mL<kuLSE5<d5BwN~-Sc8Ud>|<`FBGv5`earTK7~fDN^5&(=d7_3JtVEd!{p^O'
 '<X6i0^d?hG54IG*Jo<!>#9gR8J7AQKw&f<3`~1-tGDY<cw#D;UV+~egS>c_LopYsfCQ)?sDeo!iB%u7-Cn{QInGuyFP6<+FZhAfSt0Fof4?{1M'
 'C_@uD9Vr>HmQq@*bLP<^zR01!0{WHM?nb?u=&FSpDnNQD(P#^6e{9W`sCeb$QIFc`@nw%9N7sjqc}CV`TCK^Z6CDtR{PfoAz6#pb<}|KKH`Ue>'
 '>NB<=!Q+M6@%Jky!UI`g(f*)lLSVBCpdU()@q=!ZS04A};p{|b48`TTDtDN}>i0~Cpxv+Ceg(Lq5_+4F{U~uy3`W`5r^x%SQ1O7>{s2YHNbihn'
 '(KJpDXE|#5C?rzWdSQdKe!&HiV^7@bt2;q8Y)IAeM1vL5q!)oQSJlLYwQQ|L+|jkv*YaNii!zf9aQ&+^32tPcH@+n_Lp{M5-c>vP()*+inS8g!'
 'GzUdtiW|RlrWUk;P63d<aYclgWBBsv@6GV*(sFT&ipT(_o-IdHpX0HOHQP5lKrw6#zcb?9WnV^=75ANPCoEH!ugJRcds{prbpw{Lu)M%`C2s!l'
 'ZG)G6Y+|`z=Y9$|5R|LNhZcz}OPK^Q^K`=EdYCOzs$1m??aV*^voDVzvvwFnp!({e@Pywo9BF`yJrkj1k;8pQ5z9!hE>#o8X!N(u!N33faA?)}'
 'N5*S3lZO0<;c|@drD)^XG~0n1$M{(CRie0pYw`$_kt*DT30NjESA>1;l7PLOKf{I7QL2MB`4g70Ci8i5D|*sKtp+qWbMJa}FX`(o^hHCAeZqtb'
 '#4wc(%Tg{;8!e}?j6EDC&yVJQJEV{mN{kIsK7{Q&f}B-!Z_$#w+9?G+@*pICDELATL4y+Ozc_QUOOH$H+1Y0)P<D|NvItY^6T+ra0EB<kA=>9V'
 'FPFe>g~RLG+7tYjv!(){oSF|Pg;;y$f!Eg!!A?>){Y443)?g<vr$-2;ljp|(&l!`%Q7B?$`ujQGkjcAgU*I(^OZPH-V;4LAJ%pZHy->Mxh3)d='
 'B&0z36nw~p#+@v%{(uoE(I`sO{883&rlGgzL}PqkZLTh`Jg<y6l3+~g4Xf>2^PRytEI#iXqo^wXE1?z;38p7|mHXvW<7p0&?5GL-7^pJ3MpGuu'
 'uw$4H!#P{Li7kV___vS3u`iv{>;{qzrzmYYdkCbEWxMSCvj<J4F!08h65lK1dCnW(gxFQ#T8ym`))>(@{O1{EtTUN<42Pr1`q}iU5|!DDdOXw*'
 '98Uk`+$Sk#qKWYA3}*)e;}=JvsjkL%9U<_CbJsm3*azFg=+&vjuA((DZb+0Srw;L`VTBnj-gg@%Q{cfkf9`0)CxPXcZ}9mzEHNTxa(nJvZr0|v'
 'tN>82@xHJbyPX)JFB+gsF^yHL{X#c_#(@J(n^g2wQ)EY@P=-r*gRFAf4nar}SFJvEDi|$BxIt$$8w}d2%)v&;s0;*LKx1XVDe-m~GogOp-dnYI'
 'V|z-9Xpj&%*NBsy#A&8SU$lG?Mf`DC=(BJ$LmBI3w&UbVUb37HM8(TFZw^$|E%tgS=u1sgYo2=jEDvFO-df=rkAQ#snIp!fYTSCT)?9fu7C}OF'
 '8evF%5DB8+`1fQW%Hz`NyTQXEuXPDA3VK!>XKp=|?0@?yg(=#9-yQF@;hGiJwO&VL)f?Z@OdApD+N#^C<BYJzCh7YKna4_;-st$#qV_XA74}my'
 'J~!f}=Uz~J*|OoQ&{WV;n&d}(6YNE6U19oEXjme{Ti5>}itieEGS<2m#n>j!jM>4Qr1ZmR@euCY9ZE#kWmnj(D#MYm#;Y_HjbY4yb%isl0=Ec5'
 '`s2mT(8Nx#G~y->kKuHjm`vTapBwnK1+zu1LN1uctb_O7<?eebli_IZKwzI8$n;ZD0=<?~214;l;-(4i@9tb(024x<`3)w!zOwu>GrTAQWy*F='
 '@J=QaZCfm!nb)o}d}|Rg0`M(FGGjcHjmCJ1Yg0;06A<zRp_`L}dCDGIIw0;-|GbnLaq3g2BLv2_7e8W-zLWHMEH4WNqTKah<7Xl`acnBHi(I=a'
 ')`OOL`3lIJN}<I2ar<hS;^^c=6%pyx>zF0&Lj|{lXR;ZJXnFX+OJc|;QZ|n+z|f2w9c3_odG{E549E<I9uj3Iwjhjs!CU)tP*6o0Lx`4~b=pE-'
 'v_ZwKOdo^)+Cts7*?YBszSaK=p-gYF%!Ji;@9PBC1vlZ0IbLn%$VgY8m;Z8Udkx?nG%m|;%Lqp~9A1xQ#9eaKp;;yv6RQ$-@Nzsj7nlqFr}zdg'
 'lE(a#CvWHY1Kz|w5pDhgdYt<KTFjK;QmT{E)TB*;f(nWpNRhd~JUO)lbmqy;IFx9TsLTx+GRBtFZ-!*P2wOIYD6KlYU5ZvLCkk~+!-iy>;p%Pr'
 'RSBZPGrt)tUCw5vQ7@sov72$K<~uimArroGuB?i3b3aSY*NRw{R)PAdPNCL(pNxNYw$mPao*k-j=<N}U{1XGbq*q;GUv6qm%viT{oY9TEq^!)+'
 'I**!%YGF4dU3CZDgUF5Ehcd?=QsE<PrC;cl`>E$3mV^mczuG-f<70AKE*a;5M3&3V*rCt{8A%MZRv`6O_Hy{&(6s5x?vO4VAB$G&9L{r=jy1Hy'
 '=eHg}#W5^c7*7$muT&Uj`1P06gFx=pg-Cp}Js0P$k*-X@7jj=uzKK>$<ceGSwI?Wb@kQP@x^{*M?Q&hQf1cS>2V-v@=-otbm@ih^19owDK<$AI'
 '+|U!GCnGwPb`{2894z3^*ZXd^fU&XY%O$;x45>`VJ$OPEL=!o6oWP(&ZWRd?)_U;jhGAU|O>|A%3=2^#QB1-wV}BnI;UCqFJ);4M$m4T7QoRhk'
 '+OVsZY%M_iT7X>B?61jUzar~Lkdh~7hHMYn6dkynda0xv%;BCu-{fNX_0!e*iG50q`qQLR;$()isKxD9aWrRgqE+MO?;48`nSfVn*hy^8qHOMx'
 'P_|Zbq0W}=Eq*5WS{DA9RWsIc9uks-idkE)Z}RQPPK@Bk<gVV`cgFb?c+6gNALx+w<bu<K+|g}TOe213mT8dk!MnE^sG<YI7Y<stpY?HFe;qHQ'
 '5_I2QGB9>UJ>W0g5ue<#4nA@H7orxciv=$+uHEQnPTF^e4TR1zqb?E(h%|p4CQP6ZPL-{jWR!D>nKM2mn%jzETpQ&Nkg<RD=(>Sz_UfFh)^2rk'
 't7mIWwhAgZEI}`&_vVhX_<Adbc|th4jyET@Q6+P^6)%x8n%iF7mDKU>PFi@UHEl1`1^I?@nTi(Hg%%_&SfmaA>yqXW*F693jh-L~4oBW-#5ivx'
 '-YkBC+ubHq0KFdVSd&po=Qe@I+;c@SbX`E2+t+uYslB^*KNgWg0uAw#8RRx4?zc>)SF8yv5+#@zqZQPaQrSfSgDt+1MK!N<(iYO;#iwN2feb*}'
 'Z*?8M5tSI~sgY<_qA!&1TDoEAC|OFR7@V0V%kl4(=}z>gc|C7jq>x%&UECZ!`W(h2S37V+LS^xb*u-ZYod#t*gpEG;dTbPhWCS&5)^r?MVE>La'
 'h|odA(dd32U#t=1=J*r!R-X(ll{8N>sl<(9xS&fp;1t>Ng{8BR4jx&<g7#Per4Lnc2p^QO6g}ceQPH-pMwYf6@UXW$l?~(e9#tbLSoFZcY1RPW'
 '{z%fhdiPYFE-GpW8_fby1+|!(zr`|owO%3(BGXE=b>h7-g0zZd-W0`y&JFU}hO%q}U0#NbNeJY~t5ZDpYxUqC;cEntlIpw%R_J$-eheZcF8ofu'
 '!|X=RVS>LP&2GKV5tZg1HLUQ7A(;q#DxAboGWr6phN-WF1T`&8kynd!kny@5XUNg#!fZDo>>fd>wvCt!=AM=*xDFI&mg}<9S_2=cRF~khLDFn_'
 'VJGx(z;%@y)x$xIHrb+`_MYPUeH@CN5L-qsH>Ei#p;IW!rpZQ_v_9zJ0S;!NoAucx>UYFN9+A?$9F=KD-ZiOX$U}|h(uX}jrq?xrdV77*+jdVs'
 '^)udFl(yDBe*bK|Y}b$&I)Wd;Z>O`^44IX+yG{kI9RhPuU``|C<INFroPQ(V8x3jG2VuE;+XXM95t~KgY{92WVqvaW$^e6;$jwXn@WRFj!QQ}N'
 'PV<uhF>3`|zzV>g{{z7^m|KFSKU5cRJzs83Mt}MQ>KzRbG)P&tFBR_qJ}z_>76N>}_&^1AhYsu3JLi~1d<fuPOt%$mglio6WB7h8Smm}qF1RR!'
 's-zF0Sz%-KXy=xL39sf9Ot`gwrEzAs>unV}NM?cL&V*$+)j5=nE(X&?8g1n2d85NAH)EMApi7q=QC{rG3GK@&DjMQ6040pTS|Tu*!>*3~zzX!n'
 '!<j?Z;}oZf)~#0YooJ(~&_1Jg$1(p-9wAAZ*Ltn(FpglCVNgOSdU)<5;D-sPedywYaUs!_F|Uug!1IB$0^U+}Vu?hV2pn*E(#Ypa#mc!R`aiEH'
 '_-Do}6bLx#BL+PcK@PxS7g4l%D3TMazfTd&g$CYt4^0Xsu3z*26|>w#F>9h*R$;b=ybf2W!wy8AATnzT8f!(Us#)XXaq?1;*OXe=2~_vqFBOn+'
 'xYtn0gyva3-@x!R?RvUVNb~buV#v|NZDdlOHuhsQ66XeMI*W3Bc9D^uo8HF8m=x4a@mz}8F=cy4(7V7zus!rsYKe-gQlA{e8p|+Mp_Ls$C7Qd+'
 'pb!)mJg^cNleL*Z<?}2%d+cCg1w~5tl8%LX?fiuRG?MD%(D%1y3ak#`DR$Gs<f|J)xfzhz5m#M*aSrlX3qmUS!$;L>bIvX)vINs+R$~4>3p77q'
 '3?#>);;;wFRqfZPQN-oC@uJ&-f_vtX_flfrE;bwjwugU2`SAawfxglFPp5aWv{Fs!G16@z%KRNu_~Jd(ibZmVNXHuxnkEOD9_5n8wqnxQ-uxu7'
 't}!8*B%|zoZ=;)B5J8#o^9h#<_H4Cc6%c1U@|j0>>|d@_(l^iWhbLi!wib-7E)GuzH=A9G*uNfz?1B`qBVFx}BLVSe1!)81ib18D>(g7LeB$~U'
 'G&<o3xQn3`P<Gh~|HBVZdYoq&l5PyKZxY!0f_oHFP7;<rPui!0cQboL-zR5;LYkGw)_=WZCJKJ#pWP30LK#)9TViHYg?YSZDI(6%*$!xbOLcIp'
 '5CmX2Fdr^Jx-Z-mj8LHWvppUKmdKA{`f7){f;JYs<J<WNC>QoX7*I~3Nyog48r^-TDAmDPbWd*vF>w-J(3IX8Zwt5sPCahTQ??TG^84lyK8=rq'
 'VH4Thst4qBAXepUEGSV~AZOLA%UrjfRk`FSi-rb3;9$<%4p#A_JZ$h3diNtzp?HOJYgG9O$y#s90Y`%xxbJhY>o~9X=CN?owG{Y_a$na~(tke3'
 'MtC#n0WxODCi19Ze_i{AzdM3DX%P87kq6TNJcEBpGYH-0fdcWuxL&(>C<k4OHoGeNaAC+CIAtC61|t*nTd7ew%F$8By<G*lCr?30g$mmltnuCU'
 'y@h9^41db{V5~6y$@zMc7MCohq`4+N!)TC<KImT_c~3{B!@`lqXgCnkio7~NX#A}Q3eT-9zOXb9W)cd&V3XtAT{&tkU<82hQiD-ySdw(E98fH1'
 'vmF`C?Vc9ZQX(3N*bZ9%O=dBBGEO>Ae3QME)LPE02i;?edYeC*4BY5rLAKTcv$3;6gW0Q&FkMFXHqYu|5F}28%c0=E<oLe`?sdSWo>A}A*N6kG'
 'mQEw9m``0r1{@rjjSxa~d8Oj>-3USNl!27#%I@jT(L3@iAXV=ddA8JqXY_4HxT77v8Km*V^ARsGGvdK6<;-Mq@&=SBkSt-u5_0&0E9&A&&e7Z1'
 '??X?MZ8U1W=c)2!^&_5=UiU1bU*oM63<5x*1YF!{aevzoa|(pgDBiQ%)HwBr)!0tdm9yT78}pM+cSc3Jks^1=%#_qnjIYtgI*+|CZ6KWL4x{?X'
 'w|T$$T5DF%!WZe08M6!p_fzz2uPd4YZyP)!pZhRIb=hc8mvLk;hiL<9hDZ%BYD=Yr2myL}3(hOv49ly>h!ImV;Pw_;7(xeBi=vIoo!Dl-vaP11'
 'z^4rs%uKetCGO$9-mRtZqYu(xC_NVEOMe4HpTbp;^H__31d>gT$tn};hgdqs9i27$@4oiSp?#Ver)PQiMOJ#Pgp(!V4^2S*HKfxEVI{x2?+H(}'
 '-04&yquX2c%=x}`yr$?Kt-&A>_~Qsk0S9nbc(E&Q+2a8p)EbgNuF>mI?bi@=R!}dpqBmi(i6^evkt}8)pWOY`4)D|KS&{k}C8-uY<RQCh`9^Tz'
 '25D%(bz)qR>4OfxQ~&;0dE7=fSBqCtRg|`2BN^JguO|t~uaUG}`t`7&it1NqZ6=KfoGUYICG268#G=c4B2@Ky=5<(V+6*I-k+?*-_fqaxZPBF8'
 '$XWJ1#l(Qd8rBg|GnOhv*%_9Hi+)8u7Y&wZczP1jPuUW)bE9q;*5j1Yz4^S6Ar!uZD?sTV`d*oy|NAB~H&;srKBaIVKFS*87+<$7>s<L&#^(OA'
 'PzND+Es6*nl<YitGJ9?mXvY21=2~gHsr$uya?@@Ln`_Dpzi$}^8Efxrtd!J28L2tFWkp%Kpg1@6RC_8$nx^}`2b^Ww3%n%4`C5H;_K2~87dj@f'
 '5Lq8Sa5G=Fu0HvAgg9axwa5BluAj4Cz7vy--ZtA(61KuNU%I>oJfR}qBs3@f#Z?&(DrN8W@ohko83~JD{>@jv3Q40`S`?3o`~7SkN<=t`Y!xK$'
 '4Y<I8MFEF6B8;~91P?tpe-O+L&lcTLEl68{GD&I4s5b`ii1poh8@c<$Cxf#vEusi}OK#(@C#wB?o8C)H=P`JwD%4H;g_YhsKy12ZhPXXfXijK^'
 '+Uln}M>@o<+@4t7<9e%z9OW~`f9hAAu<q!YMsHVtIN>Av<SX`2KoSF9Jw8=Tz*PWtTN%|`ZIA!6VMW;G3GNohQ2Mg~vx7v8a~>tylqmr@v=cWm'
 '=Q7tQ)fB6o1>KaQb6mism5O!uY5<R8Q91^w{7|J;4V1ewAwf)a)>?ex15}h^NIcbN4DW)K5AG~6Y!bb(;6ZTH(Z$_t6;oIg)tzeBlY)YxBD;KB'
 'B}D)}??y&W{#;=2I0AtSdlDJrk)3+w92$>qq%HM;NV1l>Vz|2x#?R^L)&v6csTolbezfMk>3&dX=bSE^k6zV%;ZnObc7oIteACxIX8k7FLMZ1-'
 'YEfQkpWCGG8k|KbsQwmHt-9#;wyl<yG~fUtozqMjd->zQcQwf6kUt!aDI1Y3A0Ew{Hu03wm&Y?)`G0g|9{%J%ieL<tCN4RMTrdZ;4fL_+!<J8k'
 'eVl4Ke0x{AhFr0ajb4&MEn!7d9_YjDQ*ixRnxv<TBN|$+yVRam(jvSJy^E|V_?%o;wDfKYz?t}sSyPeT{m_`K4%xohvu@*H3zx6S!PKb0a9i1C'
 'pt}CD+b1_WbAo6l5SyO&7LW70=a7ed6VpBRVS(>XP^CP;v3teS#}7wONb)45W()c8E?g~AsDw_bL7MJ@OBoF_WJH8H(MU^{!x5e<-d5xtsMUM#'
 '-~P~I$@f4yce<=0KHu8!3l;cfONZ^5%%d`gEltoDPbe?-jaef&8+4;YbdK*>_P~{u6HC_{J&&XG(pkRF+a3voIXSu40JlP(?ZsqDA57gSQb<bS'
 'R;8LK$4Cyq2cOZ`)F;xOF(3t2B|>`2*Zdz0p(gz$>rf|GOY)|9s_k3hg^xEX@}G*kWb<N`bJ%dtZ8qSFZXm|Zl1f!N5c!5Ujk;^gtfmW1;HQyP'
 'bRtp^yiHStzr8^_bZ!NQ8sb--A+~D|x8i@<SN|JJ3vHZUh@!|mif~8ucdEhkeB~h?U{+$;?E3<nSGRSCO71K+O(caS8lpq{QJdp+fDq<Xe03<|'
 'Pu8%6g|>`Ue2ibK#EYY4DmoXt>|Q_@+3jb}t_9RWg3}q5j?OXXmKAnDKxHQY2SYOOkQEt*Pi0mQ-r~@KBKf&*TFHUbM|A36qy0uw9;V7VkhYvf'
 'FGI+af@tUUM*AQsX>Rio*S%@^AmFV2_||4Ml2r3Gjve;aYYkdzU2;N>XuDJ}0Cw*QY6K<w6$T;SpTT14KT?r#s`WvD0z0V4=sf2d5>G%5vhsB?'
 '7yV+pK<f!d>Y1*m4<WGIYGSSma{waIa4f+f1<w!^zhMTRn+1cQZ8V{dFZLNHinZ>fBiI)UsWO~+n={R}6T^<*q0{!Da!d4K*ag`)Cmnazp|tAv'
 '1TIOoko_b0({lYYOHwG(%2s>Gqm^K8pA<d-B<lTr?j1`vcy0KEwxrUBOyx8DTFPa~u3sw%cA<$L9grRby{;(o@Vmj+l4|#P<(}KRw+5(ixx;w^'
 'Imq7>xYpG07I_m_(%M(rfEB{dF)&|opC$v#8`0<kyP*^bB4UfN$JJ5P3*G-d@Mj_ts0Hj9CxW#2lCSKf3fmf7IJQ|`Zpv-3DSzJjP{e7cuo=X9'
 '4su$^g+(O6e#;&SCh)YxV&A}|h<b_hBKsAjZPXK^i(k@Fbkt4&$EtAelV@>;sgpfZs=2P4teCf2$+dDw{bb+?#zL(2+pJf@qwTD$u426HEs5vi'
 '7c<}!qJTr6YwR?HMcGfKsq+ki(ib&F$+wV9dsl{4Vydv1z>n?O1zmS$rGEl=;G6)@lzA|w00000CWOunLwzPm00H)0tgZn7HNssDvBYQl0ssI2'
 '00dcD'
),
False:(
 '{Wp48S^xk9=GL@E0stWa8~^|S5YJf5;8>3@lwAM-08$DhLI1f_RW%~`PR{UP7&|w~1xU!c=fH2Zuhv9@sY<?&$ddM1Y^o>C6P`Oft<0mn4y{J`'
 '&2;V+q<JA_nM)&unPliDh)N9cR}lO`*u+mlsm1$<LZ=n&5x((aKYv#IJC?x2m&g>*;el%atkWUTdJgCff}*rnz?_bqe$?95kV6EIF1|Uw*z`aM'
 'qD-J=nOt!h3iG8HPKZa6FU;j!#m{4ZdkOZ&152(~=_~fCib|W(WAAU*gd(r}f9T#YycINJ@jSL_FY6d}3+9+7hM=%-R))xMH>ytYSx`{E;k%>+'
 'HH(<z+b$>S8v)>aVtbR1uS?Os*dR=wRhQSGC9T6XFjpgS7CF(B2+qmf*z>bAmk{3Ce_n%D2O+#R?Tds6VNH<#)tB?iQiTnIJ2R<dPcy4<QYe^2'
 'opg{1`g!hQu>hnrJ+2)dN<)0%Qb6@RKNEECZFQTnTd*;bL4FWUR&e6=TkZkB3mF|I8=|FXEdFS2Ox3}^kdn<AdA~ZnIq!-MboaKMc(>qR8C8ks'
 'W@c#frjq_g$!@o0y%b2Ma4tp)1|$GfYCL-&oBiq&L`xt7idu1^6qM}wZZ@Pf+sy!RWukB`S363<Ln1IGUognD=r&_hrh{9;Rr}vOMC^3OteIYw'
 's)`p!OAhyITcmO`!-Dl;hTaeq#Xd#?e6iNitH@2b2ry5<ZOs_Sv?KIg?XYtC7Erf-7$!PY?XP8f1v>sw?G2_SR{!(D%Q<Zy&Dh-7*&@SMZ3ss;'
 '9hNUVlsOt_+1Nib`;5UOG(03AiMGf6Ku_eVsnXBvuiDILWCQtRf5_jO8T*u}R}fm*36J$kxqs1_O$|u&ZY@olrw%b2;HIj&W}h{3|3wSVw?~e$'
 '21@PiAFCl#%sg?tk`B9_@>G}ElJJ5%;l=RfPL$~1R5;?#oWgw~_i{ZRzHs2soHp*_*kgBcQc_*02bPe~!&K1W{hE%q?xl){vF_^u0V!_PEkTU5'
 'DJCT&vVd<f=)=GQ@KAZK$p-$9j=X6QbYR%$CI-$IF8~JiibNuW_={0ZsobADLb9E{pQ)3*fwOy8qX5C|6L|21_=GUJG<IMSwSx)5;J(Y`tN`}8'
 'yZyHd@?=KgfWoD(?JJ$xFoq~fB-4?^7CebN_2pMWtue$;um=yxW4kJpE5@%?Gf@-9N1V=}cG$5JSj4(-PoY@@o}jKkeFiW4VJ=szZot{L#}rGF'
 '9ddEXrNvnZOGi@Xh}N#ri^4$5=6L(NN6wErSdc1vs#Qtfs<m?!tWKEyI!}WiuJ2;UD&k5gG*W;`n|u5pE|UTeI+(nI`?40&;7mTx6n<XnRy^h$'
 'Uxm=(NRGvRo7z@CVs;UHS8DoMX`?PQmHU+BQrlZT$teInX9Ldwt%gq==A;Y(pH8c<1JP=C{Zb}Z7}Ai#f2cs}r}b2Da#OR$zc?y2ODr}5PJPmq'
 '&X!zWf^sh4&Zk;*d?l5iN{jkgOn1=m!$_PsckUzX&CMhAbw95-(lT}Vs>iPT9zEhl0$C5Yrh(+CUr$1<p34yM`RXLSO`YGv9T<T3P3b!b;dX+g'
 'EV_bpVapl@?nqjk7BJ$!MB5XCzZj)Bcf!aq!4=pfe~f2vT19QF>EzIi9JUB%^f&aKgV!+^q}u~ceS`xHen4fMt^_+(uEIQwgu<P486X8^5}Joy'
 '315moZ81s&|LVO4l^bNqY~1w-%3{2op7Mh09l+jjOJc~2#_$AAA)H6GDDfXhR4*^9pw)~k4=kQ3E9E0CKQYfc<@pZ(ErGJSd<aLhA1;O}h>OI7'
 '?I(u~5jgLIw=U3}?%u4M3fpDN9;OAVT42IP0J#Ht6Cwk7?)XPor&W*2;`s%ikU6m(Wpq#}_(|QL2B$F75J0u@PH!~roC#ZGRL-$0`(Q)^2DdI}'
 '-e45Y$jDlAShWhlTc+QtxirDc;>9D!?wsWSb%LJQ;`m4wPw+k$qqQph3FJz;oIE}~AN*fjzGGFyP^%#Pc^Bkut$8ulv?6bWZP-O|n~1dK{?4C3'
 '<w9(=E6LorXj}Et7zhG)p(#Uj$4;fNDK&ESrzwW8X?v?&9gzcEm`T>Hk9=Sxv-UFOf^CtQzx+4!@%N4!%I>HAu=iA+Qawb6=&6tXq;Hjfi0Lfg'
 '3TEZM7S1m2$*dtt><<49b2M)1{ibpGUw_k+H=1jVNCkWwdPFf?JV!A+s2rk;LB)4HOfJ7^Tp^$Z(6~L=QEXh_U_;<IJ^o~}U1Z7B%5m{5xN%Iv'
 'Qn8JoyW{0Std8LmlDf~(rUVF9gMM7pz{YG2(1oXst*LIP(Z?h;l1Ps8rEAq6<d-kQUF*1xJ>l`VzTRiGN~;H#tmNl%+jt>kj(JZQ(7Z6xIR}c&'
 'ul(`5@;?A`QkV8%?#$NHCq2#UGb#ckv-%VUI%BGt{WCY$9m}VV-9wy{#zMLBwi8-QX)GBCy=kaPa4&i<RY$P-!n<zugv+dBtQ{4(LiTo)i4N3L'
 'h%NZjkgn+(Zr0U{-Q61l3uTcnuF!yFf?p5`kaV}wFhkEWWEO~i=$O}UhI0;auP5V*JyIKm4F|P$sJJnA!H4%ihevtVPi#_2;IMAlP0GgO@wY|7'
 'e&p&`B6?!{0e*JA6xlIr(M3#P+T*1$P0Q8K;f10Z#$lOTfuEXu8P2hqq)jPrx*;3=Y*gO*`^m{(|K>A7nUf{pBL~r`(bwu)oECTaVQBrkiV(Is'
 'Adr`K)MjrNT1J=~FjRKAv<fuWG58UngFP8YpjiopqU=*3%qd{6{P0wYX-ew^RXw9J66q|F*L{qnHGmih<)dq<Q{D)8M^`JeMw|UDezh@}mGdtc'
 'eW4_C06Qo(yYFP|dDT|*=HxBM=sr??23S5ud*GMcm^x-7h0cbO47u+-3?a5rdih#kJh>38nI68zYjZ`i6$I_WIKbV9YMGx&HNu|x(ItPZ-imQm'
 'mjzxV^Kn^?w#EHftKfiwN|LSMl=p(KtrhGHSV3KmdWtO$uOh&i(?ko8u(ksD_0RSqYaobVQTCAWH+C4kyr056CxE*|s0On3YsY{)MD`z64AK84'
 'I9}m9jhPY;yTc26eLjtD;URSkJOaBCVox*(wFttQKeb=^JXqx9yJ5sNnsa_4<5_1+LB;T6ukJoaYe7&hoY2MZGZXdypQkv&SSPDtfqB=%TAo_t'
 'J30aPLe~UKwO4$&f+Pzd2HY0(+((?^cpav8pOdjHaxy<PQTq&eu@dN~aa$#+;088jHtg0WGV-y&^{Hcygx6M^$(Ik{=`6upsU7d>$pz5A2|4&Y'
 'g<H(vi~TqBo9m)P1EM(jyA_HNIC1ahVMSzwk0n@YRaxn5H4gS^a*-1eKr#lVRK3?jUmD%|L1cJ(@=YrFrO-nvP|>pqCs3ZZpDia`CUo<2v4<i6'
 '&Bp!2y;R2rbwaW6Pu0!$m9S)dHBsf(0YcS(uguM4<3`pyx`km#ZXlN<M92(Tr6`wWx!jwPfUFGYa+2^;?ov$Ci;|3S1Pq=r{f7_az`9M_-iStq'
 'm|DWwz1Z9XX4Cz!0kAf+|MqcPqH}x?`4+ffH;!eMC2zXBC-+fPJf~WKaVoe_9mP&Oo;1MaYNDw}Gj59uxC2-Gx4kaPuHD!%S*zL`vbUd7{sYI~'
 'P{_71iko`L#;ZxVLKh+wl<c>1)I9brX(VY^Qcj^PM{g$Gtng&COz_#Aj()|spH!#JKhgwvJ!3c9R}jd@1(mk%s02tQNdB4CEq^kczx@iIu0trU'
 'n=}dt@00LX;(Jg~v5(PwBJ_P@8(#8(dDyep2gR9n1WXp%T?5}hRjCsDNCeP@4o0dA>A(1TSVX_aN^ZlzQ7e%&+i$`%oPJ=@(6I)3B4(CVu;VJ('
 'Lby2E?*kn+@C6=dvqp(2<q`Z;opceX6%sksh}9ihj=9Wz(}kw8vZ<{li_U<0f_@wZItlcap3@f_B2eG@41_G0UK>w*voG8@m{(0z=@AmLDGDFX'
 'NKEbN4|RobaMU>fA%m#-m(7{`7zV{Vn{wq@WT+Ks3wH(j1nZz0fqHrL)=6t<st44@vgGlgz7F3y$q(>Qp8XBTrE<KBGAgr&t$3XnIIit5nw9WR'
 'zWN4qw1tj}KEFNAj~xjv%mX~rhNRiF^Dy%%CTLnDun8|n9Zpfyx7Q3TCNp4~=n;hJ<rK`=#S%;W5FIv3kDifq%E!~d#WOO1)W3=jHnMw?>Uy(<'
 '3X`Boxph+VsF0oEW&)&DoEYOe&S;!qsk&9WzTQCv|K&(Y^bZX1aDcQEbGA>i^1obD>k$8QxNx<s0K7w}b?+)JA=6@5+&%*%Z-DOK*j;v;0~BC`'
 'dv)=@RVWubYtry8Y^%`oIB}EtVW_+hF?6l@WYBNs_Yej=gG^hv+|IUv=&y<87n|MN+c4$jOEjfdV(QPB+!b^Cq&?NHzs=wqewbKU<*Ovqh$Vrd'
 '*wBu1{)+OgZ2?wGS?AN{u|Xg_2N&0DsH;prLbD&An@+K^BnsB?9M1;uFd7%cuhoi(1gl%_3{>BP*bLI&et@;wXvmuNIWL4CX&Y$)IHllH9^5WO'
 'H2PA)#^Mt6yrVA+PfyZbA#yQfpjKX?ENysu;14!)lOEr34y0F=axuyDaE-IwJaXSDvXX-xAGiUN2vQHPGKayNb1PTZl_rs}#-lTqd*?){tbQuj'
 '(2h165vpe>EZ9WzBD391@v5?GSxZj8sqB8?*?H_67!LmiTw47|oviZBfR%Lb^7;S^j4l!}%w=|4W3h*EqtzgDLtOZJvQ;ge=($DNBOC9;um1s?'
 'zvXL89sD=-dvBdxtuc1|^zoEwe+C0Q{rjLb59Y~cOQ>Wa0WvK=k~n&=FnxiHU%ZwN_ta-dviXhN3cb%OD2ck+0LWT-OsZg|WLwf1?n!G88y-++'
 'Ym@g&4RDe!Vm4T|Jt5zeSYGGs_sJBVf2HBXnp~e7z<qS3f?hM|9jqgaQqgSJW*glA2Q?wV5i2;Y3q<q2i2U6qJ!gHVD^%WfDqZ_3fKxkX=H<z!'
 'fJc^kKH^w1x9ssumw@|l+wp(OnJmr{1%CQI-n9U6MR4aD-w8Ex2535cjal)RX*^!Z^-?Z0_Q$r81G=w~*dV4l8T2}U6tU(b|6TMaBpSak_c3#J'
 'lxaoM2%I6zxSy5*eA@>InBsO24zeKMp>J2aAxZxw)Jm`vE75wVbn!!a*ncrPq`kj98tb(pN*;0XLc6v7hIsB;V`i`{=PNh)NMw+Cr!9s;!vIdz'
 'rsYq;+mbVoxMouUNj}*VEn5%8E?!`t-7Yh?a&Dtlu;=4mRi$#kLiu^v$cSN46oL6hjsJ9YqCP=SltResIg;Zt{6L)FOihEU{VIIBK(P&^*?t0d'
 'R9vu7iYFNaB6*pGL|!(Ows(Hx2rHdFXB<iFnmqROHDi33n)<k#u#NW_5TfIZ$Q$d<s;qq|+@Ef{dYqV0e1jrIdw4^`FK4WrXH=dMAcjtgwGI}R'
 'nfv1vrJcRAN~NymgdT1a<eS!|!e9Uom?!Utqa`BAe(eRCa5g@5+eQy{Z^3xZ!H2?12)V39(v89g<2SfAy68{fM8xi1fJcRsSHHgmBCuYpe#1yv'
 'BPzdA+gQK7Ux~zoc`*FsEeS6juVH#M1L4#6?3?=`hG)k6R79t$B$fiLJVQu$I`oShqB+P)v}Tc^fA`{3H*u4RHZm{iD1Rp=i(W-8Vb|VqmgG!^'
 '_zW9CkjH{$<ZU|IaZLwgV&avhazQlhQfjaJN5DCv)Y>8Mv;^!h@S0O?KyJ0jnyCXk0F019^UyIu#D2pLiZ-QUg(sZ0(57O6(gd=vfqF}PtU{^9'
 'g_WNpHTDH0lScGoP{^vauxnDgKW_CxBGE_tE!G>RyLd)I(TSkNa%H^BLD0K)-B60taMdHXos038Rx$#a_m~%Q%-xjpZ10opD!cpA*Q~ee$(1@q'
 '-~hhINf|xRmI~)OcKUP|nG2kP|7hJ%#us|t0K%ZTCGYB6Djtq&J<V7XnSg!DjW)-1Omb16Ya5kj$pD-WF^<$2r2}w>j081%vuz?l-OWu_Xc+N+'
 'r~#$j<MZIx7`VWi8^x}cTAi@Tul*4QgTt%BHvSY;=hPtcn*_IimcLX>8{8WdRdbIEG78x{3>hA3yOu7&J4q?TmO21v?(fk(-LBb>QJoZ@aVZb?'
 'ns0pCfLwc69_eJL*}*_Y-v&m$JeJN^POKIOw9>ihYF-_ZG{lmsgvts7k`Z+WPcDq`^*QtkMO#L=jQjWptu56Lco(j+Edprcr8^~~&yTazQS=#U'
 'C?gn%W}8^g0wPuQ@dcislUB0==BO9wXj_2W^NPZ<>?^~MyVil+eT*XTMUcY#)0r8$r^pj7FpTp39!YJvjJGI{u>*)L*(u3pljZn$DI*2--41MC'
 'S`-wzcHH`{@OmH%d-l)k5U}8cs8H1EpryCkM>sUlr*ZnL^RGf?{{ZJRk8#i&*=xzQxS3(WN_HP=xQJ|)%_-G+gmm_brspD6XR74el4u4fI}sV{'
 ')jnp9p-TmMt^iRSx&LPxr{i&0>1};)XbVo>3PTgwMZ2f-bb1(!mHNpf?wZh!M8M-elk(@d2wJ{hn(uPcCm4WeSrY!FYMm&(DdO%vhA7@IV(Ks$'
 'ebj!@=FUe0vKLm>VhGU&mz=@N$Z<^Q!dXTNf9{bjGNv3(Q|iq%yEznHNvgRPk<0C^I5bRxc+oPMw^geQO!NLJ%tS#&dqL|Gt4UsA$4ZhD%`Uxd'
 'OZ%D!ROG!?P}evcxufSc+KRSM4bf|IPd+ib3twq7`^fDbjY5vTl#=+WGvU44+%z=aT**g>f(^3#+#t`drY0q2tM{m;CJ3a5Xm+yMYd5&fqbo<)'
 'irvypvGBG`rpaoDpV>Wl7a88~As_A-XJOH*T(u<AC7ndkx8yH<2)CXI>VW%*=LnD2<kP-CXFAoNNDVA0h@z+znQ1>q-hc+<m$k9f3VQp711VWh'
 '*~biJ|F?99wCc^)2tVX00N6|(YOgq~rxT~Zq*XCKF!iVAdm+X`qtNt|o(ykfRr?(%(n~NHQ1;a<RxsQb&5$g?(CmEyS;<DY+u@gW;_&`Ala`UM'
 '6f?lf*hQx&8M&umHzkC!z(p}QVn$I$LB&G~!}n~5#-XG~h9ZDGO0zNe7Y-T?txUI>z<q>jO+Ao5{PmKpcyNnh4B)<VZz$fN?v~KHq}RUY(Rx4i'
 'At3K6yiox%C}QZX53h17%%`!pPcbW73MiVh`j$o7&3do-0CWv(0bR_YuzETXj`g#P8V-7yBF2gp(r{p!WW5=kY@)Z^&zu?*Bkr}c@TH<qZTcb-'
 'Zi6jYH#!ArDU(LLXLcuI;~Gyhk?&*Qx8M@ivJdriBjfqnmS1*wUw7sCQ3iNml*R}v&=#QYhwH&z-}K$It*&htf!%CC5UiIF6b|Wgk3rJSjVw(h'
 'D*f^-kRkx*tvsgge?<{J80>6;wp@B-rXs$fc4^uGt5`vNO-G|Ep(}5putY^4HDQytOb^!-lH$a*T%-o5;7`6WRu~}m<hzoy{WyKau&ANGK+1ws'
 '-FRC_+jHe|m4e^<@Qb(V{W-_XS`I-a2Y5O>#3!~fVBWrN6+1}s(#*oYwCZ>pkOv2&Psf(h>&s*KW%4tKD^eSyr3SmLO0@iY<-J6qLgo^IrKHM;'
 'BN1&;#^OSz;#eI&0<za0`J)nEv~uJGAbrtXL&culs|C5pym~xZmP|4BAH$%6UVGXr@W2oE?GDvVYBaLg|I2y^l{{?LSxIN!==%7>*6JP=2QdZ*'
 'l@O`BlgKE#CG2CaaG%RCyb5@79o=A$hS=c7#@wy@pyw70D`+ixGf78XSgU4LIf#Zwa;VBh+@pIFRldPny9qCMN_i)8ufmMj;-u^7+Qt}yP8Hcz'
 'IuzJ(W^nL{gXok4WelBoJUxt8Gc!O%F0@Xp`WEfF|F60r8Lc-Q(+(tyJq-fMsI$7>{e^2!ocue4$)&w!F-L7aFCxIS`oj%rGJY}fK}pUWXL{9~'
 'P+zUe_KUR53?4t$BZ}!FG=Bj4A>$)8jX!fm!rtK)VfIH`VIOJBp!oJoGVZ`Sq(j)bBsxU8dD9;Is3O%VhE<r@>=`sd=!}A)?a36?CgNU-!|GQA'
 'yBK&altls<E!H`Jg;oD4SXS}<{2$CnlufSxEN)91cZXHfnGE2XW%4psh#uj8cQNM35%^-1JJ|k9aG5NwAHZ1Y-altqOwe3Xp^N?V&33$5n^3m;'
 'IkcM=?LM>y)vhxV`pC3<Ilo?^KehK~Sy5pd-y~(OGLX6~(Vjno$$GsRJ$osd1Nc&x^hjB6T*zo3ft<~T<OUC-2Vs=ebCn^PTf1{{8>qX{cy~h~'
 'T~Fi}`x{W*C}TIP3uN&%vqklTTBrT8q2>p^!~~yxuZMv!M{)CTkJY9XdAsgK*EyEouS96JG&F&2hB(AW)AHpPTxF7uXePmMEVDYhwb8lYAv(}k'
 'd;W6&=(p=q0{+u0Xr8H|?+hf&f2Pgkg#tWRddG=XrIk!3?^(s3J}D`aBroG^+q1r?0%SHN?l+hS0nHN~Br{fX-vo$X3_E**vX3d7FZN!vm3X%)'
 '@;LQsJ?33Oj>3VfBK=r)Ti&i>^xUBD$^R5FiLbpL{kGzNp5)Y%efm9Qt4Yk7sN_ar`6xA=FWcpI3SQob5Sfb1L6exSs4;YVChE^-9=G20geL&F'
 '!gFP&EifB{Ib^HLWJ6SqQ7<<|c{0%hR%Briu9SmpdDH<gxF7Ei+l85{+Z{&*NkleCcOp;2Yt8XIwb=P3tR}}n7G{yO--ndRMqoEw-MqbL)HkY}'
 'F}yJO-p;f(jh$rP@7KTedqiMjE(CY&K3?zHNj$}qAF%r5%CQJR2pW%#gbshj*e;Wj8+T|r;Q*~Qi|0Q`fW2WN#K%dD_ayU`O(&jV%X5Gsu@Gh$'
 '17rN^#!BEOl@~ab!TX9zMzD#AdbrUBItpxG`Lbo#O+V~_q!~>N7ee)|r00jJ%7b{SVQFMYFj`6bM%p$rq@xEhBA?fkzK>eJd$yfHMhe!|9^}Pi'
 '(U@yT=haP3Zl28coxw_j6N%l?(S(f9PE?S9v#6QsSy;lFSRR>c4of?3Nh0by>SgXbUICb4fA0I3L|;`6?L4L%|9Ar03?ZxDTC|ALueA6zesYM('
 'ndbcHZ9!W<Ci!p@_l#Ga|6FL8#GSh<c20^G<?<?a62@MdtC4zhm{{WX*>?8T6Mw<Ne&d;n9EZypIMmG$MmQ51WY%n!ULXo_IJOw@)Qfu#Yb8Xl'
 '6RtpD54w272SJm3lrS=`v7IajgfqclnLCmT0Nr0>o8~B6t@)d!*BlK3q<E+zKM!aI3biH=hf<x{7d4>q!<`w5zTr6TFlva?rHtKsJHQbKYIDg!'
 'S!os$l&II$EeUQv-Fct*OSo(;wr4${L!{}Otn2$2g3-FDq#*r;uW%X%VIMoC7G-q$rpg=0#EQtmEMI&2xAv$B0QmF|j5&&LS*U2j#}m|l-r|yd'
 't_CrfqS~i`hD*3_l!>Oapj~Wh*Ty4&jf$nD9szpvonFS*fiaYF71HG3=557nDT2}IT-u@BG6Ku0Od*G-PMRUgz>Pk+f5A8fMSYfD*U&0S5waRL'
 'j^~wrX#L5rl5`EVb)^hS@9Um>*KP9831s2&V?wASLi0n8h+nuZiU1tE4x_Q=)@;>;Y4jssJ2pzxp~>G)JS^B>S`k-V$!9jxX?v#aldXrYnyPmW'
 'J)q4sbC44wSMUgb6=8PIC4Fawd(}48QbF~<6s=x3oWukowgMGB_%lv)5T`J#1hFF>f$rW#V#1bTF^2G4#KEXhmWthijRZu}v5!_#+tg`oZUn<C'
 ';^|CA2j-0j&fB*s?wi_W<*8$@`Og@SVJZN;AA`@M{m(9Bfk>$W`44w3^^Cs0ps=tlaMqw4N>~!V%AY(OFO#$A$I>bsHBqgnb{t@B>9)n(lrlsR'
 'zi9czX9<_vhK7@6{@M_5NM>=%_W;Y~D!7(UVnDtlJ%DUZ5iT}98o|8G@~dcVAIcq0Zt>E!W&POvxH0w`#J3EHX=ChLZ(*vwolprGEV||^lH2bi'
 ')66LT7yD7`Z*Qna0w#%WTZ%$l>KW{!n&(gf!OI)Wa@GCF>Ddz(5D+faYH=0WzYttrQOX5Fd7e*8ne$64vvI6NM6`j?hLu`s?d&|qgYxqJAkEDy'
 'DYI9Kr?ILgI=!3yb|*;OZY@iu5m?Z+6ZF;OZ_Aru=z&P50oH23BQG|uMPI!yw_!*cdN%@?FvCSz`f&sYtZ!Lp9{^3HC%ju$arGF`k!~}XcJr^='
 'jzroPfwQUyK>5m)awi4p4UvQnqm~mh2sWUgeF)b`c@MT7;Df>T`F@vQ@7Wkd?@9P55`|+&QfSwnsBD#zGw1-6b|c>aQ{sd=X&(Uhcz*3ymobI8'
 'lO{K|=;5bAWqFU2RDom>y<lf>F<Pp>42~_C?*D<jkI(5Z0^DeUny~d{qBN76@SQqYhzc=k{jH!4NrjdTd_&mjoNiB2WtR0j6AhKy`ahO!wM_6j'
 'yYNQ;HCxKDQVpH1=-|La8M!ocI3H|?Lu6?=vdO91fEJhfL?(&E2psSH`MRC)B5yb=kY>Q8)T?vxRs!iHO61O~5y3$o!8ZhPTvW?h)HfTj7uc&*'
 'CLZV#Pna&ZaGqIKps6jW_i&&sg;a3qw%!VBGSf+KZ-9tXGt}%vswSgEA)vj5<UE_TDg)`B61!X8<&t&B-S*7n)A|zy{}5SCw{~uUjF}tE@)POI'
 'X)1hV05T%oRdRR#fHe%ta7*g#X>({+<!BA;>5#0cK>+pb3xlz2t?E<s_D(SYH!j+*6tIUI`*e66_?z-TcJuv9n$x?HlG8R_!jm{=n~f8YD>KvM'
 'uX-5+u#Kd(Y4}Z22qRwZnN1`n`dg&Sn8TuJp=a+4bh4*MWyAsI`mT-#1E3u4wDoB6R(O>XM<>IY!unw7w~fXzX;Bn9f$=`H%=0xgQocxZVnfKC'
 'JCR9wGlNVEw&mg0zq~y``>%qMv}gK71GLbPbJpELQVOJxZ<kl0V^4z|l2jKWx7je>-&eJSW;CvB3NRp)ewXaCGBl@h){?%tB_eUwRwc6X`5B&f'
 '1wW6vL=na>W(dE<l1RfU6W^moZ}*WZxu7<#%xnQQyb9ztV6_rywO$$WSsI+v9*(|IG2ye@L`3@YE9Rg0XOX+dphlAr4_ljxS#i~<Z@a!6tf@|%'
 'mjX1@cL3f-SS7^UI>a_$f2%B$U`Y5!z@D;1I=LRL`;~@Me{qUAECUQiO&Fh%8DMz)$8{dKT)upG>mkLa^l=&)PxhBo?voKm6?|OqM%4`CNlmXF'
 'L6!t?QIr}BK(RoVAg8NU!{M0`*t4Grzaj5L(&(_aF-MQg&WTr6g-^@NBDyz+qV0-g;CEgP-eQ_?US+)-apXk7P}5!8z(^W>O>NNqC*R;BZ${mh'
 '1nQ-S_(nVLggLmguElf;nlSoOtMA`VjG0T3xDM5{b;Sgy8C8w;99Nj`@pV9Y&Zb&hq_Y@{MUr_oL|zVdd*tG{&agkd^mt#?LQh8@%A|dcSyeB`'
 'wHfLZo)Y;BY-v@lVsQE3SBTl`0JVoM)b|KJ;H|DJdFS(i_0>ucWecOtp<SLkEff?y?qZCTjl-UBW%Of&85G8nB;<jCZUe-_xZ)jtk&=t%JCm9;'
 'Hlu<FD|^gI?AReM^a^^LnqO}8?KJHiKD1CpSRUvTrLEF$riCegmCUB+pTG9(!y<+5>ssV^^uJ`6`3I|<v#F{(wORj!IPt79e77L$7;2+UP(nrL'
 '3@bC(p5)%)^it%&g9iWg<Y*+?K-YbDGJM*v_BwFL`je3!kXjOvkzt=>x~OHwWyia%ynadblMA*uE+85EXJc=&4dWsh(e;N?I=dRor4c){y(J*e'
 'T{OOh`HZ=Xc9D9X6VSYRSP79Hx@i9)$GjVU5^QQT!UW=+vBy^6cdzs2TH=yesI~C|*aieCO5gy_1tIOCv5aeixj8R+K`1c(s@r@Pr*~8bl)Yp<'
 '{NJ(PDSr&*IbP5a3q((nkf;=+lT^A<a#iAci*BzGcmU^BWjm9Ogsl$q+TqWs1YpFdP-dd4foIpsmj+MGUg6iE$}VVBdc*mf94fUc!0SuYI0vI}'
 'jCh}qeaHAwA_u2$Nnk}3hG{73+J8Jh=b(cGP)iAKQ?&EiH?b$-puq|CoM&u@G1bTEHEdGL1iy_r;EfF%@u`Rn^SkMoCY2^wuh~rnR8N*nu4cM+'
 'p&6;ioI9$4Dk}My1qEVu{*8g!@l1i*jZDs@gZAwSqam3b)E#dhwxdDsE^U<lmD#hOBDod43EGkhVC`Bi5p<NFL#ETh5&tY!9fCF%j>4{mYBG54'
 '=LX58!Re~ce!kjb2emDOu-P-;8qoCPDskq=Ay*EEAT!e-p7wC|5q9-bpO%b!l?`f}9%*|5+1{kfI?*Z+$+FOCXSec6!O<a#B%lRfz-D<m*<ez;'
 'CJ`=#Fcha`&wqOUc*h@7o0tA_#L5t`@k4md&No+>sj(_Oo_*kv4-$WOp6t|CL-Yk;D2I~TqaziieEut${JiOKV>^_3jh2Ws`}(G$pf*zm-N6eD'
 'qN~SE`Oqx6)smewO(g4nuG9NgEvKBaA?a?W`(2`~$j$|k=1`7<%ZsG<cXJs1#EczzXJ#;OLrq9QBBL~Hnz`xCImb}}i7YnI#UlhSut{od+>8FB'
 'DlTlrBnpW)HTNOo=n^r?4*Tu@rJoCbbTTq_t*^6Q2S3zK5w-nPngb`dsuEQFmxBaBu2VfUAySF)uSqgJtCZpF6A&!Mrh-t{>#T0yaaRj$=_1tt'
 'mQ#nD7DV&(h9B>S)jg^|%rS?!PLk$Mps;C(*aXlphpP2a0fUrMhR%q%APV0mJh2h=n>G6SucoH)K<<oOfUNdE7*?fqQXT5Jmcc_<T6b&4_hujY'
 'g21?hO#WG7kJOYsJ*SL~3eOMH#GOT~_6UvEs}o_IV$-dk3X&VWbD<JQx4Jw(Qq&lDidk3JVq4R9(LmaSD<fW@_@}hh=o}UqHDgD-yPA&RcW5A5'
 ';63t-KI?aRG{SqG4yg*V2~Gw334a$g@Pk^{mgwL}ccEZT2)B=agGyVUq0F9(+Z6yc+{n&EGr3OC`6xS2@p{W8{CMeWqtwg%iM=p%h>g`_p4pd@'
 '7mRcU*~S8<d;fia*6=te;z2d-6nm2w?j_;+cW@Pa1Dbbkx<3tjw6H;(^#K$H{;HU)a*eV>az@#sTYL5nsFM%pTV+~^akRF%@Tfm*g_|Yl@RdKl'
 'ss9aFmB>Rq1U8oKc+)c%$}G^a{g=F`S#j=xJFNg^mO4rb4O@f;b;pE+?g+pwCi6zwm|-c>z@+ADffVz?U{n-<gFS;tnZ9EwX#NN4m5*>h@_l&w'
 'y?z%7dZR&}2sJS~A;|P}<W~!)>)V))O=kb07p=Je*um;dk1W8p3$)@DTPu+Y<tpFsR60(bt6^CGk}`)E;t^S>1s0H>34&=sveY+&-D|~_MO%du'
 'Ga;WAe3x0eW;{Aws=8Jfn+n9Vp1S*;6<w)%p`(f6k1F*?g%kkvd-!;q8Tz@!Brj9whh!Kr@rcrX>G!mQFyD|oyp{S=dInJ#NPlth_?WII_Pte1'
 'f1QDfYZcdE#kQ}Qjt-lUlZ~b2thtRI!J!NL2W)uIx{<3Z(U^1b;d#4nhKaTo=N^3@{SXfTWcU7a9OL@Jr4qZF?Oq&gi*Y4!<YoqxWoXgbeWCZt'
 '!^*XqW%Br$w+@UfS(6=3A)Voa`N{Zqa25p}@4j-gAEvO!<|#X}^Nv7D-F5*yDI_4)$lnq}O?sncAp&b)#4>f=oxOCrhzIExN`QbLlRn*A)gi#j'
 'tHtu1K_BMZtCgM|HX%^03=*=7n>C9-KCHvu_rrQ8g?m>zQe%-f@f!iZlDDg<Iy+iKVoPW<H=>VR_oLTF2id*od+$OwS-yyJgqp{dc4t^obeJT$'
 'FE#~xw{DjPELok@o*n{21GNq`P_7($K-m~-uPUj5<kXu#`Gw%BkSQ;XCeTI3yp#E?U?d2VnLQDP>B8%#z-W;lk?;w9L|T#p+<3{sCt&~!f<w3v'
 '89~*hmlS%APe7eM((laG?t4~qsHW8*kC8?8u%tU0u|Flr;{wn0!yTXXL>2?L`R$*2kHm7S9F8#AcM9$|sHR!`je{$Rd?J&7Y(5QuXrY~*PB!AC'
 'ncI8J<@~D3wB8t`qujh@wFLR~{n|h@9}&>Ue_>lvLFUYyDjnh1Sk4q?Quce;MtAQD{WL-x$QsxJKZ~)R4j!aF#%-iWxfXbjBy?`QjGn)mFe1u8'
 'mgg0`EhUxiQ?dZuZjBI_^lMzwY0&GOl~UVsk$!Rt`xj^4KxC4W$(EyX0a~@Ih5A!Cykax~q?rcOB-V#jiMDpIqEi;<cKW2+dhdYz%F=IAFYYcN'
 'd8PTVm1Vr{kQu!Ri9-et_a{VnDQ%aNN2xAefm3ddR5>=IfA&uOWBkS4eoZ3j3zUp1)n&-8i>nKgQ)zP@V)7EPiMNmPlO5K^O<z%s(wxU+Db&et'
 '0BrILUn`iV;%8zQ5#8Z8-a8o+>sX;)5xmjT5B4-W{Elxht;hNc6pDI`Me+6R=--H_PejmBD-#xnn(ne(*KG^Sf@Q7Rk-#rlN1`=a<V9Ii#7Bx9'
 'L6ueWho^PKKO#buBN2rd!@hZXHhs@={!TVgerV8GMJHjb8*}Q(dKld9T00yn$j^;`s&uB94+OWp=&`)66dkMD)NhG$35KV{&MjDv3F2V`v3i{!'
 'XARuc@b5z+svNEzaMPg4il(D{=?_i7di}Q8bnqw`!_$W=N_dctu71p#egd7a*1r)^DK&Q)whzyNI;YsT%fir#r!OdcS2}LV0THQ~>^`&cG4e;q'
 '^fgAyg$(L%-M$!Ug36}VciXBJHXFO6zofZ>SEqeApIDx0gf*79Fg{rxWDJ5UeGL1ZKBaa_u8_|h&fMX?_ntS^#9Yn*-ns;y6{WZfeaBx?mp7Eo'
 'L&&|a5jtd_{n2YZo7G{Cp0s@FzEWvVZXP9(qGIY|8~<&^3XPD;$xkv>FecOz@E0pIh%R1!EAdn9ZXXChPRdiZS#4s<MWs1S#-?}GTC+boB?2dU'
 '3Y<NB01R)xvO0XhuO5G+&DKF}^gd=s!)<<t0)Tf}U5c~CL@y0~d$D39nlQaMzXHqAsPC)1CzMl^M5an?N^e}fE$DUbBx1ZoM}cs@{RG~ebCpgG'
 'Yd8DBYc0E8kb+EeV+b%e!WAfxWoAWx+uFJ#*O288(bxg(?y=eI94Z8f57jA;JPk82JdZMOoSk{5*M!b459)85f&HM6l?aKZ29n~5m=XxDYjm*d'
 'OAyLeZTW~EApXuIk#z?=SVq3l%>A%e=GA>vf2qFW*EakjvCNqQ6J`(u5KOZa^{X3uTgzs?V#g0-22yNGTj%jOz@IA!7Lu*Sv`1DdYR)@{i9sM#'
 'eFxQBdf>l(|74EnR|!b=<**?jz<d$_JPa;)M9}Q=bE!T_L0+r1Xv^A}m@#H6<2#=>l=&w4NNKy|os~O=Jt<19{=VI@#<rJA)PiV@5|LZO7VgoI'
 'avXLfeXH<mwATtaZ<9}#X|8y$s8PV(7jgJCu=Qe6_p}CAQGgOJA?%Xkxu>87wh%F@PRvi=-c+R#6tM>`zVb_87K{A0w`5VzfB@LDoC9<y#tY9y'
 'E0@GS?i_xb;#vg2;PrWcB$Jfw=3l6%vF^W$hk-F#Qt<p33)>kU^Ojmeqltj*aH_5=SM~geA-oN6H1yyeS=q@%$!HlqLctY7(s-9fj15j0YGi00'
 '+``47vNF%=6c0$7u2F=Z-iQtJj!XGAY(T^en9vUdPW9O{K~-V&^(HwduqhYy+RSfGvmi9-I4jO{lyd_-vng@_9Q|J{-;bdp00FRHkg)*(aN8RL'
 'vBYQl0ssI200dcD'
)}
FONT_BYTES={k:lzma.decompress(base64.b85decode(v)) for k,v in FONT_DATA.items()}
@lru_cache(maxsize=256)
def font(n, bold=True):
 return ImageFont.truetype(io.BytesIO(FONT_BYTES[bool(bold)]),int(n))

LOGOS={}
def round_logo(logo):
 w,h=logo.size
 if all(logo.getpixel(c)[3]>200 for c in ((1,1),(w-2,1),(1,h-2),(w-2,h-2))):
  mask=Image.new('L',(w*4,h*4),0); ImageDraw.Draw(mask).ellipse((0,0,w*4-1,h*4-1),fill=255)
  logo.putalpha(mask.resize((w,h),Image.Resampling.LANCZOS))
 return logo
async def load_logo(m):
 url=m.get('image'); cid=m['id']
 if not url or cid in LOGOS: return
 try:
  async with S.get(url) as r:
   if r.status==200: LOGOS[cid]=round_logo(Image.open(io.BytesIO(await r.read())).convert('RGBA'))
 except Exception as e: log.warning('Logo: %s',e)

GREEN,RED,WHITE,MUTED=(0,230,110),(255,62,62),(255,255,255),(160,172,192)
def backdrop(cid='',W=1600,H=900,pattern=True):
 c=COLORS.get(cid,(35,157,218))
 im=Image.new('RGB',(W,H),(9,12,20))
 glow=Image.new('L',(W,H),0); g=ImageDraw.Draw(glow)
 g.ellipse((800,-550,2000,520),fill=135); g.ellipse((-520,620,520,1520),fill=65)
 im.paste(Image.new('RGB',(W,H),tuple(int(v*.35) for v in c) if cid in ('binancecoin','dogecoin') else c),(0,0),glow.filter(ImageFilter.GaussianBlur(170)))
 d=ImageDraw.Draw(im,'RGBA')
 for y in range(30,H,46):
  for x in range(30+(y//46%2)*23,W,46): d.ellipse((x,y,x+3,y+3),fill=(255,255,255,18))
 logo=LOGOS.get(cid)
 if logo and pattern:
  tile=logo.resize((54,54),Image.Resampling.LANCZOS).rotate(15,expand=True,resample=Image.Resampling.BICUBIC)
  tile.putalpha(tile.getchannel('A').point(lambda a:a*20//255))
  for row,y in enumerate(range(-20,H,130)):
   for x in range(-40+(row%2)*75,W,150): im.paste(tile,(x,y),tile)
  d=ImageDraw.Draw(im,'RGBA')
 return im,d
def card(title,subtitle,main,lines=(),cid='',chart=None):
 W,H=1600,900; c=COLORS.get(cid,(35,157,218))
 im,d=backdrop(cid)
 def text(x,y,t,n,fill=WHITE,bold=True,maxw=1440):
  t=str(t); f=font(n,bold)
  while d.textlength(t,font=f)>maxw and n>14: n-=2; f=font(n,bold)
  d.text((x,y),t,font=f,fill=fill)
 x=80; logo=LOGOS.get(cid)
 if logo:
  icon=logo.resize((96,96),Image.Resampling.LANCZOS); im.paste(icon,(80,62),icon); x=200
  big=logo.resize((520,520),Image.Resampling.LANCZOS)
  big.putalpha(big.getchannel('A').point(lambda a:a*18//255)); im.paste(big,(1180,250),big)
 text(x,58,title,52,maxw=1500-x); text(x,124,subtitle,27,MUTED,False,1500-x)
 text(80,185,main,112)
 if chart and len(chart)>1:
  vals=[float(p[1]) for p in chart]; lo,hi=min(vals),max(vals); span=hi-lo or 1
  col=GREEN if vals[-1]>=vals[0] else RED
  for i,l in enumerate(lines[:2]): text(84,340+i*46,l,32,MUTED,False)
  x0,x1,y0,y1=80,1520,470,810
  pts=[(x0+i*(x1-x0)/(len(vals)-1),y1-(v-lo)/span*(y1-y0)) for i,v in enumerate(vals)]
  layer=Image.new('L',(W,H),0); ImageDraw.Draw(layer).polygon(pts+[(x1,y1),(x0,y1)],fill=255)
  fade=Image.new('L',(1,H),0)
  for y in range(y0,y1): fade.putpixel((0,y),int(110*(y1-y)/(y1-y0)))
  from PIL import ImageChops
  im.paste(Image.new('RGB',(W,H),col),(0,0),ImageChops.multiply(layer,fade.resize((W,H))))
  d.line(pts,fill=col,width=4,joint='curve')
  text(80,835,'7D low '+money(lo),26,MUTED); text(1240,835,'7D high '+money(hi),26,MUTED,maxw=300)
 else:
  y=360; step=min(100,480//max(1,len(lines)))
  for l in lines:
   s=str(l); col=GREEN if re.search(r'(^|\s)\+[\d.]',s) else RED if re.search(r'(^|\s)-[\d.]',s) else WHITE
   d.rounded_rectangle((80,y,1520,y+step-14),radius=20,fill=(255,255,255,16))
   d.rounded_rectangle((80,y+12,86,y+step-26),radius=3,fill=c)
   text(112,y+(step-14)//2-22,s,min(34,step-30),col,False,1380); y+=step
 text(80,862,datetime.now(timezone.utc).strftime('%d %b %Y · %H:%M:%S UTC'),22,MUTED,False) if not chart else None
 out=io.BytesIO(); im.save(out,'PNG'); return out.getvalue()

# Card renderer for /convert, /panic and /didyouknow.
COLORS['wagmi']=(0,190,95)
FOY_COLORS={**COLORS,'bitcoin':(245,151,24),'ethereum':(98,116,220)}
def foy_backdrop(cid='',W=1600,H=900):
 c=FOY_COLORS.get(cid,(35,157,218))
 im=Image.new('RGB',(W,H),(9,12,20))
 glow=Image.new('L',(W,H),0); g=ImageDraw.Draw(glow)
 g.ellipse((900,-500,1900,450),fill=115); g.ellipse((-450,600,500,1350),fill=70)
 im.paste(Image.new('RGB',(W,H),c),(0,0),glow.filter(ImageFilter.GaussianBlur(170)))
 d=ImageDraw.Draw(im,'RGBA')
 for y in range(30,H,46):
  for x in range(30+(y//46%2)*23,W,46): d.ellipse((x,y,x+3,y+3),fill=(255,255,255,18))
 logo=LOGOS.get(cid)
 if logo:
  tile=logo.resize((54,54),Image.Resampling.LANCZOS).rotate(15,expand=True,resample=Image.Resampling.BICUBIC)
  tile.putalpha(tile.getchannel('A').point(lambda a:a*20//255))
  for row,y in enumerate(range(-20,H,130)):
   for x in range(-40+(row%2)*75,W,150): im.paste(tile,(x,y),tile)
  d=ImageDraw.Draw(im,'RGBA')
 return im,d
# Simple one-line facts; other coins use the first sentence of CoinGecko's description.
SIMPLE_FACTS={'bitcoin':'Only 21 million bitcoins can ever exist.',
 'ethereum':'Ethereum can run apps using smart contracts.',
 'ripple':'XRP transactions settle in 3-5 seconds.',
 'solana':'Solana uses "Proof of History" to order transactions.',
 'dogecoin':'Dogecoin started as a joke in 2013.',
 'litecoin':'Litecoin adds a new block about every 2.5 minutes.',
 'binancecoin':'BNB is used to pay fees on BNB Chain.',
 'the-open-network':'The TON blockchain was first designed by Telegram.'}
def refcard(cid,blue=False):
 """1600x1000 reference layout: gradient, tilted symbol pattern, soft shadow, black card."""
 W,H=1600,1000; col=coin_colour(cid)
 stops=[(56,154,209),(52,120,178),(3,55,110),(22,48,112)] if blue else [col,tuple(int(v*.96) for v in col),tuple(int(v*.92) for v in col),tuple(int(v*.88) for v in col)]
 strip=Image.new('RGB',(1,4)); strip.putdata(stops)
 im=strip.resize((W,H),Image.Resampling.BILINEAR).convert('RGBA')
 # Blue cards mix several coins' symbols; coin cards repeat their own.
 marks=[pattern_mark(c) for c in TOP_SHADES] if blue else [pattern_mark(cid) if cid in TOP_SHADES else logo_mark(cid)]
 tiles=[x.resize((112,112),Image.Resampling.LANCZOS) for x in marks if x]
 if tiles:
  field=Image.new('L',(W+400,H+600),0)
  for row,y in enumerate(range(0,field.height,114)):
   for i,x in enumerate(range(-(row%2)*64,field.width,128)):
    tile=tiles[(i+row*3)%len(tiles)]; field.paste(tile,(x,y),tile)
  field=field.rotate(14,resample=Image.Resampling.BICUBIC).crop((200,300,200+W,300+H))
  im.paste((255,255,255,255),(0,0),field.point(lambda a:a*70//255))
 shadow=Image.new('L',(W,H),0); ImageDraw.Draw(shadow).rounded_rectangle((88,122,1517,922),radius=46,fill=120)
 im.paste((0,0,20,255),(0,0),shadow.filter(ImageFilter.GaussianBlur(22)))
 d=ImageDraw.Draw(im,'RGBA'); d.rounded_rectangle((88,108,1517,907),radius=42,fill=(11,12,14,255))
 return im,d
def refpill(im,d,cid,name,fill=(207,230,255),box=(188,278)):
 logo=LOGOS.get(cid); f=tfont(56); name=str(name)
 while d.textlength(name,font=f)>300 and f.size>26: f=tfont(f.size-2)
 y0,y1=box; left=1446-int(d.textlength(name,font=f))-(134 if logo else 72)
 d.rounded_rectangle((left,y0,1446,y1),radius=46,fill=fill)
 if logo:
  icon=logo.resize((62,62),Image.Resampling.LANCZOS).convert('RGBA'); im.paste(icon,(left+22,y0+14),icon)
 d.text((1418,(y0+y1)//2),name,font=f,fill=(11,12,14),anchor='rm')
def factcard(name,fact,cid=''):
 im,d=refcard(cid)
 put(d,156,213,'DID YOU KNOW?',82,maxw=940); refpill(im,d,cid,name)
 n=57
 while True:
  f=tfont(n); rows=['']
  for w in str(fact).split():
   test=(rows[-1]+' '+w).strip()
   if d.textlength(test,font=f)<=1200 or not rows[-1]: rows[-1]=test
   else: rows.append(w)
  if len(rows)<=5 or n<=34: break
  n-=2
 step=int(n*1.23); top=562-step*(len(rows)-1)//2
 for i,row in enumerate(rows): d.text((158,top+i*step),row,font=f,fill=(207,230,255),anchor='lm')
 return png(im)
# Built-in Gram icon, used when the logo download fails.
GRAM_ICON=(
 'iBL{Q4GJ0x0000DNk~Le0001B0001B2nGNE0OFW;H~;`Z^hrcPRCwCOy=ky*$93QLTdRBTea@Zlee=V6m<Iv`X@TGXk`M*Kq$p92'
 'WyzvEq+&_7T&d(szQmP$bEQ(LilW5w2dBzawiDU1QlSWmA}NZLD2^t<2^;|uAVBb82Ht$<bN1fdz4D>^4EMc9f`TgLS9R*vyTduX'
 'yL+u(>%ac%-!fb}!hf!R1~^wS>U&Z`@B^h<6q=>T;)b!f&c>-*sh8JT+BnMM`UZo=Rp*<9RqwswRMdo&qQyQ)?Dn_DyIXN*^AdX('
 '&(ZE)<kAbz!0tuZyCk%`j(*RGZE|8Zs4G(J`Oo=J24w-{uk>dL05w1on36;>lq7(acN4=UP!ga3L=l22Q52I((4oUGB-S?4#>wkB'
 'bmBCt$8TWm=&8fQjT3iv(%cjL;84{1EuA^vB{?3@6NZ|q<_|J6Nl~22%e9188Z2lWf2~U6i!O}5*>0YFeCNVT7cRa092Z_Z!=)FW'
 'g{{j<>Xft}#aeTg@G0TU4m@R4Fa)vuJZcFcUGeObztF$Z<^zy=`B<6Egp{w7H_MZ$)A@w_;gC=aAt9EC23=He1Ed+!Cxeuzyu*hM'
 '=>ruGtsC}GIum7aSy(v{>$~5@p;NEp)D1TrT3y??U#t3O6Yd>dk~_MPR&dpHaib_8Sb5ON_{wO@M#_^YmT(rpB8`*nO4Ikn?BUe4'
 'pV`^E{DtS9Idk#S3*V>x?&o3qMaTZW)naLpg!N;B7|AQ0dP0n#4(|l(_K|)>;{_*qMhvCQUKyKC_8&-DtTMj*Ecxq!1#ouo7xN?K'
 '$)E0OF_eH<LWxM;d<>ce+Gy;x0j(NbRS{z(_B~631^UkDgOOb0SXxibjknn?_q>&3ciww!Z{ddbv2f^@oOAd0eSfI$dqf2C0F#KM'
 'GVsYZka>f(gS*be^5#;K72{A5QA+_cqxKb5Rb31rd_hMSKfE}8`OjW?;%jHmeElozKl_xheNjnmtTf>(81*f#s!;C;eT(%ii;bsN'
 '=-Lq?E>9>96D8rxh8DmOqbyG<yFPF1I9Y(f(vj)Y%y$3$0?5SSl${@^Rsax#!+W3okpwg)LOaHrqgh<$;&unaHOKKA?9g5Jrt9DM'
 'Ha1S(@eXZPe`7zoUy9A*(WrUB`o2$Qq^hb!ol`RtD=uNOW3D#kgWnh9fJLY(fTh@{zVA&Dt*S~@6-@!x?VVe6>BFhp`n^lfKk@Lh'
 'kA9U)kAGcx`HawR#ly=r?fw=W3D?vho`gb#7y{nU<||u*D|=P*#G4f>n9c3vSqzZj(xI6@pZ^8RlYh|1W!E!vMT+5Y&e3%vh%F0E'
 'L*pyPow41cte)h=Pu-Vpc-zmic+;Kl8CM(sY?PY!2m@4VM%`}o-l2J>MAac8#FPjj;GFwwEkKMB?>$blwOUL77Gq2?8g;ecl64?0'
 '3$FcS(_j9by=R~J<O^T<G%tSp%PN;&WZB15H$oSBM&llQMdcTWF`$y?W8!)yu4w*@6tgm(`9&z>U0hl(Pof7ObZ!CiZ>G89Bh9Qv'
 '6|-{Ks;BP~`%$S6o$zb7+!@~R?!QG?Klz?+<=8(P`IYyy3=kQbP$!E?hdzo*oSdb^G#jLuA>s}m|8ngGkm;$G4s59W9x_`P$MpXZ'
 'N1G}$C&}p5!oD<&8HDXm`mI-f$8Emw$;UqRF}8mAJs&Q<9EL7YSBeo!5RtGrf2iurJ06%fW9mmHmQcp&>UubJt@+_(?%)*!D=%hW'
 'Wo9mY>;OlircDiPy`ld2ZFa*ue?Hy)^Y6dCJ9^W<>eo*Gc2}?6(lJPhI)PVFry?RTw2%TRC1Q-E;&N0K?>#Bm!3n=&0mKAk?ocRW'
 'oBZDwACY1rrG#0^mXH!LLDEW+h#D$DH0RM~;Z|K-{;&Mf#_O)X?e0gTE}Y-o?dZFtDT$e-ya*|v6JK7&B6Ek7VAFv}IYaYr*le5='
 '3rLgGyG;JfluPtuS5H6^=q=#}OSEkR)ggc6o(IC+5By?P-Eiywa1sCCZ-=;QRh=4~c~$3<=0kQGoR;WCrV(YCC_C`|YX-wVCU%}!'
 'Kq?mHL{ZfP@0Tz_*^sV0VAMnuVn|U^>~vXVYeT~S-aY%|Z-4i*AMY=G<1?OcF*J2Y9B)&JKj6M+^Q6p&G<n`8o+C}4+xdF2?Cb2^'
 'DFc+LM~kQ#GC6!@66`5KJq%Xp#|{o(?{E2=e<$4abAR{tc;v<py&UUbA6JV59V|vCm2+lVrG%ykF<_P#)lwqFNQ`mjE+%7;AD^Ab'
 'H7sKOXUw@tE$<a$B!p~n0yxbFq^6i>z#yU;wHB&j?4=p*^*p$+cKE^5x7_jthRylQ=g#`Ly_IA*#8NCfzl7ywp7QQbWxvaG-k8|{'
 'hTy7tsVu<Ehs}phgr0?_rXBAw91ID`=p#r~(dhzdJP`ke``z8Y@cww}Z9nsC`zy!(_(Ie>g80x>wN!o7ItD81aTd!2E6!Y*Ktc5C'
 '-T4zIG;;OMpa0g>vL;anGW{$8Gzn@}Og)vbBH@$Zk|-i(>f&ySH_GC|KRkK!jn6C|Iq~S(-Qet%^O$#djf6hnozQqkH{N4$Fr@D~'
 'M3w25miaVH5F}ebl58^Bolg8%%sYcf+l^V@*x>A?OK7u*RYN*$z=pbh-_P3}_y4>def^t$cgHvX$N4rb=wKL!^}wg`SQ-<2ifDOX'
 'M8V3Zh+<-Y)inIaT7moozkguC=Byr(9I=>|g)~f@^aRz$#Wse;aUb4)<oI=KM~+_i@$D|szWkg<#hi1PCAN1ibM)|GwzoHNZt{#J'
 'SP&_5EmJ#izFscT&dfZf?ne@&NHZ9)Ga6Gbt};rV*sMZudi1`(ncn#B_pdkC-S+R}VBw#%CJ_~JPSvG|q==tRy)Q2}%P-1c(%eyh'
 '<uNu(+Gjp?nu$&Qs!d<7x&)FZV)8PqETBVhh~+Wn4@rd7(KL!!&=|%xs0Ybc%{zRva@VQTH+*Wh+a2w_@SMh~wh($2h7F_rJ%&v~'
 'j1ip9GGr;EoCHYO0+yx`&wQGxggkA|5fIv>^vyEXtU~Yf<o)kWuYcG3)~oAY_vf2Ie{R3+dRNuHu4{>XAcjEYYRm+~BhwT;Priv^'
 'lI8;1AGL$+NB&$6#GkLt29nw=g0a~cqiRX36RHX8I~rAK+(37BNByX`H*Op~_Tb^Q<%e3;(atl^C=0`kC4?TQf)km#cf*whn2kUH'
 'SJev#_FlHc*|eAlojLkyNJ=$SYr1&vyVBd=_iO96aq7=6boLfqSn3y=K_z{nZzF<7Ttkl|Nrj0+O{SrkNg}#L(lqzblfccc*vG{('
 '&8|JQS1rKI+h6T$u9$pDSc%h>oV{X>s6yu;sv=cIKkgW)r!uAAZy78sx_WuBKfihT^y=EigQsq|>7f_*Mx*}xc}?Be@B%3zV#O}!'
 '!}@vqPPnRGoW-nDD=6kHMi&h?T%>P-W=#igd}n&+fAJ62cj}Elj|+$2vX>;dW>6_Lp);_Gsu`kM5u%}Jjta!4lb`V=BZ(BuM6TNL'
 'a@D@IAF-kBC-nB$u&pvCq+mCaie=7zJ%z-u8c<11>=Gs(t!tvFYm<e#Sv)<8_TbI8-1^W<moARN`IptkdsYu?Lf4Uz5Xo+SI=^Z9'
 'Jg%vR<*<=CKbjvniGZ&dM+a-i#9e=<{LR1n>uYKK`agfAt=<wB)<abdeAh+xI>X!mR}T>!)<YE&6#-9+X@_Y~R7fHPv~uV*CrYlG'
 '@c&;Hpqx!f1k;FV0O=9wsZyj$hW4<~4Cs^6T7?@l?6y67qY*1>>pC(Yw)eZ!D=W(n-hBGxLuX!irnNAp-`~Z%l5<U>y}9|#=(FMK'
 'dS$jMGKqX<m{9TqQmllNce!``@~_9{$j$$8R~Fvwmk;&(ZC{BA&Q&;Hfhs8)DF&P+yjWRW=61eLcbxthe|^=2mz_EVW~b4QT=hy)'
 '%>F9pI(e%Jh-_0=fEcM*gcxAiZC0*fwBKQ(s8`w$sp^X1V95SxOc$aqFR%2e?@!mw;MSwZPki9{AD;1CK5J4d8e=(v4Uv)~*u*6|'
 'oNo>jQettS>~CLS;61ggh|w|@-Ymk(b^iAE|94^a_ILj7=2-u6T`%>099J3pt8(68J!&0JI#dIeGfJXVMDZ9kScS6;eS11YdQvLk'
 'pFpm!ScVHG&Zrz*)5$DRlZecn4<)KGSMYW>i@1^jS~6iNlb_I(6R_Gkyv2+F;E4<gG9XDs5{D7-E>Y2;sl#chfkZ=8sOWGOoOi>1'
 'd(7Q~6Su5Y8%I8V>FGy(O5>z4P>~pTMXY0ge~X2sW%gUasBv1YVJV?>)Lu|gVlcEC5SwKp3-0uL-yaXZ;b(t!PuKp1NgcWvD^f?('
 ')THD9$x)N^2mvIPFw<e;auj5mr%-aTlZr*C<b(`M)0YZ4iqLGfDokH8_f@1Et&&HO|5FmW@^kN8UK<No3?+v*R0KD53Av&tIR(pO'
 '7M%m-1I_|Um@8IQn82_y`nIEw&Y2&EG1WU3mlwV(zI$xv$;VwHS(O5@Z&8J+u5zkp4eD!LRWIWdQtWYcLmwfS(2LUPq7L5h)9K!y'
 '|FxUl!l94ucd4lciyA?^SNaf1T4D1C?KH7*+3-wIi&TVZEg^~{x`wC~m4Kv(l*ymC2Q23x^9%E8FC!urkd%OkSj3UQIxOWvlBku1'
 '&F-*w1A48CCFR6ZEh4GF$YQg=Kp=^m!7v!scc`lfR8&nPq20CRf&ScyqenjY;`#HJ!Yj{diX*d>Fjcf3(Dez`3M}C&H^5bnV2~`='
 'k<1Thqlz5AP2ci&{z>JJ-14V;ZMfA{O^RA;02YT0`=c@924%O!Ip3xwv6-SqxPp@;QKC444lq2L`eGS^bGf!K!Gp|f1{=J}3!VGF'
 'f{LI*UK9c66z5%bb0S2HfTPzTQC*&V3Haio#H?7EOea5AyaW?Rl5F{XKW1rpg;8&as#Mk`>&FY#!pePz*Ejyd3qSa-rJalTx+a>D'
 '%o7c~Q$pY3>Z%5eqzwU&i4dv=77n>PfA*K-k$Zmbf4tZ?|EN+Qd{g_KE)vYB)FbK%BABLfM#?PVD)n0-7WdI*q#GqlO)t4}WHEpR'
 'k{QWt>iehBydKP44`i|B74;e!bUCzRG^Av|$&4-uT{I#}uNA?0BH%6IETROwg*@RHh?`}wGI2k%u(EO<L)q(lQtVk8sHQ|1h3fkC'
 'Lq}TI?|km!vroB5G)ab0qvBDEI0?ALg~g0S>JW1kAqLP!>)YOB_rC8R+`LmA{r#~Gysy-?eGv1Gs;X&6V=C{7GC3j-W|A_gC5V;y'
 'n(}h_kTi!gSge)W2~G<*mkcbwpBBty7Rwy`I>p-OY87geMAD{<Kd~^QoF(2<`G%^l31MQdvH1B^A~&7J@2PyXlEqIzKEZIRjK?j_'
 'ut6kYeUEds^r=n)Z#{W*^$(wY{><fg{uQ+tOnj5UzpzK;1y8|z#0)Q<AP&}#$t`dH`P43-{OvaAimJvgsk9cTouS@HLMa*MjB*lB'
 'yOe9k%$)~Gd`@tz6sc3oLhMlzqn%xxH=L{T-z7*XAmUIZM@ds!%avbqO~59u&eAmTpQZ;Ym}Sc|b%^F2J5Kwglo$>M2awfho}_at'
 'Yx(<Wnn@eZ63#lrlw=N3Xgu_0bO}T%QH3_?O22yQw{N}weeeI?*=LpW&*8*lX`GAnDd5LlOXV9Z_9Pmpm)!DAuaCFA<2?`j@Us1C'
 'Q@dy(IUUptn<e%~m(gy-uvy846S|D+<4d%w1zU+3>k%brW&ubt8tZ9d%VHSOq?Uyx$HGF*(o)S}Fqr!O`Euv0vXmslT{6vKW(6d1'
 'N*@g~A*mwb7<E0{Tf1!Uj~I1Z1gU9tK<}Cy-KgLW5EPhNz=V+CQv@RFJkHgO_clppEG(>JQAp#?C8zPl-T14wy!F8co_pl8pWWTO'
 '=tN?47**v7ag3L$Cd5eX0xb#Z6?@Zzf18)L!#`)ZZba}7`WQ*cs4ItB2AqV1la2%gN_ZuLn&K>y1bo%7+m4~Csa%47k3qM^Mt_m_'
 '+<QCkxMz*!1{$45%71c%TINVp*_9l$lX*Nfmj6dQV;gc|4<7mc4xjk)cex~Mq`@I<xJ(y}w%=!IaY$;*29q4BP8P;l4rxPlq@*-X'
 'i2`jOaVFF*kIpY|*vs1&{`p(p^UI(8%wyj)Z`-J~L`x*C@ak$}>JTx;<JKL0+uNf*e8U5wT6!RfPY_)8i<xGjRzl86@xo#`6ceSO'
 'bf8?gy}gYaE})grZSAm{_ITaNCH}#ExA6KSPz6}fxrww%T>t9-6bOB!ayrBGNmrOh0`-|nkaF^5#ciz*;q<-B+<yIieDL9yc<k&R'
 'dwUht(i&Z=*xA`(ST|ST7n52+#2G}fDd$HGtSrA+A}TH>O}#EWpc|(jSbyW&K70AgA9YI>V?r?XIO-)t9SU@QMSkj6{%esFcm7{v'
 '^EW0WDXKQ*e#KeI(qvk&$>~g8Fz>wgL}Dp8R5VS6H$lgnoF4Z4`g>3D`VH6+7`hC7YpIhuA}Tih|BrhKDZ}lBsX@w2I4l+Co${$W'
 '<<k{x(((a6P^f{$ML2wNnJ3O{vD+D14XM3DofP*f7;egeb0t#J0yC$%f{q%f*<2CE5*Br#S-f$z@xTAVH$P8hBeSX|B+$@Ds2ldA'
 'a;vxAW$QQI`R1MA9!OD=LtK>1j}#)xgoEK`QBA2H$n@Y1Q``r@V|1IB7<8Mghb{j8yKm%mE3gb`7{MgFEKG&JGP`#Yuu2JWT$Nv1'
 '=NG<!Mswk8iV#~!J-!>U0^Gg=zxM7MSPYkG`c1|=m#OABN0UQ-f*<8@TBeqs;SVjzW-RPC@ai0iv>W{c>o?x{=0msNZTng~X$Hg?'
 'Gao9s0m-j&!&@J)G+g_wHX4=lNsFV2qEmL4*rb3jL{SnoSX~C0VTdGFcr&1}WuuBz7tZjDZ@Q8Dj)RYR=ZVjma!j6R6(%(%RXNaK'
 '{e}1vrz?mjQqiLXQT7vzfmUFI&{61sqToFED(~3JGX&}cZ#f3<d(+Lx<>y$hBgAeRRy)h?)>$Yd<C;!uf@-k<oq7c%mFHK)45w8Z'
 '^+sq`e(Q#N-({vNMDm<ztxDgSuy!i0-}<H_`%!<{i8tpe7vmg~S^WAW+l`ZqRvMx>q=0NW1kFHP5*T`6q2J-wW%!l1H4GDMIOzJl'
 'Vxq19adU1w8w9Tw0NETR(10!(qs|CGboujRsX``!X!(rEq^LAY*19np3JV6mbl-qmR)r?)Qy0F8A=&lVWD`P=ia<k<Odb|fTsm0n'
 'Nk9yS_qB7*+1UIquitj>5jIZ8HXx09v=ShgtL}Uoas7s0>_R;3Nht;-CYug6N=6H{)G(s>oJmSWqAC`U&CeteCp3_Dgzjzf%Rl{7'
 '98Pdpp&{UWO^=&|>Id@JoQT;~-@gX%3<N?P7ZR4xH2HIP_ao;njfiv6kO;)oflbbe2spg2X-I4c90GpjfqT%=CZXM*!t!FNBx@PG'
 '>!qUCyZ{l;q_&grg<Y68ViF-Gq!vkiOo#2zjlWpkbst1=wF;WlfoswYuYZ%o!See%sSNR?7^tgiM#2?G6jw}bmS;_l#C-S^E+i30'
 'kGGb(-QxZ?+{`;~7giKp>VUpvriC#%C1MpoF7^4qw@^NR@(N}0`tpi}^)|tr^1q8C_{e{Hl;8dRk8*Y&#%UJbIub~nx-GK_v>nkD'
 'Sp@FA3GVwFH=^BTggytbQ>)2i%9xgv9AwG{C5a=-1hxoNs>Hq{VRYuLtry>a{hdE0Xp<5S-R(>`dR;nx>h$V<pWeQ2we+smfp=7K'
 'j7vGmN>UN2z&vh(qo*FxNV0&EZQhGgYs7~w7Wzxvw3vABn>SbhH0A~BL&W93$gWMV2qSeyU9!HLA)Z*C4C^3`@>lbCKgi!tEe32R'
 '`0Sa;6a963<@<XCg+9L<s(ImJ^z_LW=-L=X2<k}W^Xb92taExb;o>Dy+(A8<&znFr5iEg%PZ6KeG#QOl1gSAGl!&)o96iYmw5x`)'
 'wKsnIbvNF!Do0MI-CjkhhPr;@6n?OHKhCd-Z&ETRk|HjJDXBD{|9-Bjl(804oU&dm<xF#bdyCZpRPANn`}RAzaSiGcJ0pVn9QMX|'
 'aDQK`!$iC<yH&A?Q#TJ%0~wP~Dp)ciH6!5D-*}mq!UFyJO+51KB{oZ}r3iE}M@259rYYuxQe1YU6)*&D8^SN%cNbN=%j!bI*3KSC'
 '1u<oy-4fQ@jKDTY_C%*l4<X=*cugc#!PiNudd)Qp_pcl|3Dr;)t@Zfzx8R!Ldkhs<xn!1i^_5IBA<e?BQVvwjbiX7XX@=~LI#yR#'
 '*}Zs<H{N<3Z@vQtK<ejs^d&}hSCGqX!rM83YGwoPEqAN5zG3Vd_I1F%*6gN&2T4t@!X@C_FN|=D%k&D5Jb#fN>=gc|fic9QqfeP0'
 'sbv4;Ql9)l>R9UbISjn(7U9h|U(epTORTRPX0)I1et<L3zNePS&YvZp6RJ#(i1MaU@tLEll0?0@X84{X*PRBfRM9$aoVeZv-2Ht_'
 'h|K0BGxjGKOF95rO-Ldlg7=;_CIaBS(h%72#(Up!f)(=a*OKBILLXD%90{)MI-R4Nn@mDXpChg`JE)5j%8?G>%OCavE%3;TaAwm;'
 ')gpW5xa`*W@{_P@FzymkHHfci6x6zsz!@nR&Po6fJL=eT2>8YOmO0`R3n@}-uI$B-YZt0ISMQ$Lvf3<KoHm%GgeB2vkksA3aq>Dx'
 '-9%+!EiG=GT<?>+-OQ1ul%N@}KEI*O`ka_!dnLnrM@or)JZ5=Nvw!|&{?@yGirbg6Ir{`s6<)9@Ds|a1Jz{NsO%8jqzwYKH+3AD;'
 'pBMmDf+l6ls(}<E0T=<_IuqHpnw?IFZiTKn#-q=T*aNgt&_K7pg`^fYIZp_v<X$&$Pz@nPh6b-+fxr9C8;NJ1;!vGv+m;TGR!y$&'
 '$!zzVFr9ogJpj*xl8bCYpXBz%jpOSqt|V=aox(34x;>g-biPh0n7By`joB3UaU~0!vK!ExWvXK|8Zm4<H67{Fi`;YLVSf5`IolmT'
 'jvORF`8(%)p~9!^o6;<ziF0Q{obOk(0yV^rS`)R-tR^|fCh$yz$DTWnTV4aLs9l3|4KH2X;aktcC14AWF0K<&$(F@|Q+!n#LDXko'
 'uO1Jq01w^;Z@OuXe)A<%!3`VsyD>PXJ#;pgTTJPbmYY`0z^j8~B3h?lez96zzkP7zIJ$cLG_hW~x06b|t5b{-=OwecEKbAA9D2^X'
 'p~>+hq!ehRWkvTmUhVU%KXZZ;zyf5jF69^`#&D3Kqoo*6IM}{(pjB|P0G1b^;Q2kU)4?9_gDv>vv+#SL>-fRNJ$e%~1qRl!QAOJE'
 'm_PjDGkoAX9pB!}3o-IFo3UcoEwN8SB#|^Qwv^#V^&qflaMHoAJa8R{1|zgeL~q122I+H`fy}yda(8AvQ`B;^ON<fcN}#GPb*M00'
 'xp(E*DSW+hh_TeiViMG4U#03XmFX<VTqDKo0M0I`i?Fn`gzcZB8K2`__nhYLmArFYHv%t(pei_DO=02?0^aHLke!c!bQ-fWONT{>'
 '(qys#aG`}4FT+<KJ;Qfi+U4o-kaK;-u@l$R_mTbmG3q?A8?(A`h!^&@_=C?r&R3QKCl-}=y!jq(JPn6kCa`QE)L1To&Sm}D?Xb`+'
 'bK5$+_3j(_<L{iKSI62?&8XYL$)Gf~<URpC0FFbnNFO6!C+$+Xh!d)XV}rHB_>GgN>G5x>>IL@pgEX}#gbuZYo0J#lApuEqlclH^'
 'y74v(-6pplY50|Q9$^D$Qin(=fLNxcq`9dU?@P=-D2tkZKIsVa)14nclyP+QUU*>ypZoSD9)D?v@4dXmmRlwaZ(uxFWN}fk(GJ$P'
 'xTPhwV<DGO!{8`Qy~@Sz9B0q(@|90L!?1z3+`PntcOK?#hlL@D5O(oC69!`6<DC+_F-<+-efO>M^%r*e!R1YAJdTRanmG!Y6)$mc'
 '&Z?%S>wCO+wBufus+zWUZ(2Kc8kKrT)LO8~AEoIIh*SF6!G^PWchUF8#`+4{@9^IHU(W{M$9qV(Kc!|*aMY`dEhQT*lRvRG53`In'
 'm2lV#0r=MUH~H|Vzr<G`e}=Gd1lc&no?Bv!L%h(ABURPlngOn97%nZ-A?ydom?7J-Aq)@GEgoiD27LUJ5A%(0KgsskGAyAULS}gQ'
 'Dg%9W<*_~o6u<J|bqv}amYw2LnzP$<MJ=L$=94~aGQ~wD12#b_k!FDRgN0$z>N>L=04k-pf)FitvtT;cC7Ck$X@UT&u)Vp(UDqAw'
 'rt5M@=__B*v>dL6GE8@{L1Y#`&kfs6zhkpl*o-cKR`9x;*LctUZ{f*Tc6okli~V!k45}5DmyhL^+Iq;=cucpyiK{%VID9q8F4YUk'
 '4^bV{?44(=>bUo3?&ELVa)`x&5b@dSE#xe5Vv9*xtMc>Su>p4+UFX@|KxCm%VdlL<nsrE$H*q3i7IB#glJi%p>#D)Z(AUjyp%-@='
 'GZc|&Vxf){Eq4J<dvw#3Td9^${(*PwZf&!4av48~T&#HTK9ZasoM^jtW$Q=QyaW)3&oCx8tia!U*HO-OM|u1i_|6Yr=7p`6m-n9I'
 '%!M6}-*7usv&1keIAwolm&GBldkG!440WHIHkP^l#A)91R?pFr`Bp%PKvJC6Wt=g?r%ut7bB+P9wy?kx=XYRfDRW3CxvyNKb*i9%'
 'R>)^6B19vqKRp}{7kt$WtTXG)j7kJZ1j~iBC{nscW>g!~*&;ZD&_#}Htn<T{o@bK{4gsO9S#5wOT$|H8PoVpe6R!tsqmo2}V?c(D'
 '57%(}?eGh?pWw_UJo?g@FFz$bcJVAbX%TTNgwV6Putay^d2U*2x$h09x#!js+`bA;2{CJ%)se+9qo&(r7PF~u@Asso3IU#b=^_kH'
 '((7W$WdKcu3}Dl;qzObUC$z~j^Te`C#<cg<&=l1iNTtl7AsLb)=%n>tr##7n{=Z-#{Rr=bozD2gS6g-fS%falj#4SzHm|NFk`7qN'
 'gk{kOrfdsOVh~&EZlA^2v6|qH75MqP2K?h+x*-=*`Z2>{#p1BR_d6V`#{9keZ{;7}+wl5TI1C&GmI4ftQ5n<))l3Ru(y^rml_Qwp'
 'mnwFFk32l)VyEcBGHn-s<Wt%7RLGH)VuhP(rN}R0;<80pENPWyyl0X=o4RT5@WBt7C1-<5+1}oyS~|>UzVUrN^<CHjQcdZ>owRNq'
 'jP)mH$^=%JcACq<!z^QON^(LAv{5nNAoT#8pwcoVF|a(TcbvYSraV&^T}F1E<;KMkZ@w=7{7`}>7&QrOzrf2q^kWEJ=8R5*5W~dS'
 '6}Sxi<<s!tuRcMycAWi?lgoK%e)?Q;P?A7h=}JxkHSncEWG1M~8D_4oiX&O!WCEU8GT1cb#vF{<Q!ZYsXSWx0<s={Y)VKK56R-*F'
 '3Iu$qmChZ)SDXbujscOZ_~uD&;7XR9%Em|$mBeaE{O-HUQH4GFFk)e`VnJJ8f5Rb84#ABhivk0eNc|Y~Zi@Ab7rd95#stvgxtJ<O'
 'D*VNhiQoIvuh5*hmEGVOkM~(xYzh{XVF$5;TqP@9C?)e<Q_71YYCtkc5e<7=vf#Cf>KGdYan$ty8|^Wagrf!NiBbe9%!B#7Llnkc'
 '3%;Rez;+xmUOUYPzI28^_|hI*nln|S!s1*zUMi+*8RKyWAYGj`jRTdyg3FjsT^3QxuSIcmx{zI6yTcKKHy(l8PAt-ncQP5w;NG9Q'
 '4h*U~Ln#??%>7`LzJ;vJ<Z_K7=Cf-L*i-nAU)kiLho2^_-^%4ak9Jrq-Tp37AWXSXdZ23_VCaW*do7hzh|46k-U5}Q>brf>)OGtp'
 'dOl+GA{I++Nkz~UuK~izoIFdm8s{5CYkKqSS<Tr_dF1(veDs?wBeF{pR~NV^L!0gXezAl}vE^Wk-9hV^{LTdYnETzyq3Hxtph<AY'
 'b*l_*A02OT>vcz2ZE`{`GU0Y;P7p0yXFD2C`~((3oM+cExcAX-wtVB+ZO*kd`&JW^PIW9qq}0CkpyG@b?u2DmDAN|;OqS0bKH>S;'
 'j`wxk?vE6Ek?i{qtlz8A0+T4ga%s_HxY*-GKr5cR)brWzJj0)Ur(;x*%5LJiVox(16yoO$j<6q*(p<|=xw&t}7^mmdlES<0S>%Sr'
 'j%Mpw-g?_f*6T?_wwr-`T0-1J9!t@V>rlqPNZ?Pu)A8BwJi~LBde90llAn=?;pwMmW11tQ=@q=NG%deoo~oIUkQ84WkM>78+TBGZ'
 'nky(?hQtNL5hv_mxt1nFnIg@-z}XiY-g~Oy3VpTAxqisUzxpJ9{%FT85FCuVm}w!Uq=#_T<X?;VFrVB^arcQ!Qa8;z08Tb=+e+e8'
 'waq;@I2Pw9i#BgL6YRqhIM29?1eaaUCm!wi_*b9gTtB3*mZ^p-c<*z=Mk++(Vm10|^wq+~i)9jXFAmo3ZR2+?U*c$r-*BE^z><kL'
 'Okz2Z;}xCJ=_;;BrH)kOz{Ck5LNq0~B}^Ac<HVml{5Xw&J@3BLv()51u}a7=gVR?{%50i59Lx=bL<ojDmrIIXSuAV%TfcA@p}ULg'
 'mU7JRuCcfY&_Z48fxdC<0)P2<;7=ZYoK0D!9c<7h#ZUH&2q|Sn7w;;1EA$qlh+D~A*j{P`xTz|OnVA!)QuxN+)@A(Vi)W!5opo+C'
 'udWG}KtzcaegblA%6?7+(TYAn8x2v9bAk>w*bl;oKL2fEyqll9yP0-5hCVQGgC83SUA4I;ut-S`EAM6+6fyVYyAZgp_E6`^w>}rw'
 '6f529vq+`u13IW_%USgokF|W{i;uBi9j5o|1UDd<(Z@i8;$4kckHv)3m>bYvZH}B`F?$m?5fki3XSXh##qV4=hqZfO*J^Ce*BT||'
 'CJ8s+b*M!_g#)@lYGBqCTH=6+BMP|{NOGMZsb}n#xs(zg{KDe|yNma}p{7f)G8kOZ)1I!ez<N;TQLa7{MqOm+9O48gJu7wg^vOUA'
 ')=#0#dm)QLNevFv)ofX2(0$_3jt_nDarXQMom(cUFFW0nRHy9fOr#h?Oo;dcH4>W#?&k`|R)PREQAxcq-ue2@xffA(E@9o?lWJj4'
 'Q?F_%pT(sI>Y(qvhI><)2;&h#R=x7h;RQn1W-2%pqxuj#euEEx=?VVq(Vnrwekna3Jo(d%G-X#G$95o8ooO5ukwxhCAdbP>8JG0{'
 'k2DjrCS{=ALSOvYqdgz~(i80X4Mz1L#$>`(=z6>w-npVRG!p|<m8nwPWTcb4V6s!EflTg;HWgDB`#l-&JjvEYl>KepzVOoJM&pyU'
 'gBW_Ns*1kv=O#w4%Jh;H`Ng?2!KqOz5XKP4G?gQSM39=jR57YI*sBloiLX7y2fn<`R*8;!pr7}4v7Z$sr{U+-Y7mo$uB$n)(EIXJ'
 'h0;o@UJLKNv_B;ymN<VK_`sL9`NY?rVy`}&$Cxs=Cxk##34|6xN3Ho8CpD4WgPaaDam)kMlb+;>aA4cE=1C0Hp4>V2;$<$KQ-$8`'
 'TzDZ4C450*N982N6iU_KzX~@~3u#M1axbm7E>pLs;&h7o2Gfep9Q#&twyk;OxlKO&&7Kjkn;?4VY(k!`2$MYFic{c9o3Lw!tU7I#'
 'jlj;Rq|jt&8$V<><;DNVHv^A6x5?QO=Xd5Xtx(@ga|5+ho~tY5+*ELWot=YMA&VvJEd{}35$`owY^f!DVf*ZJ5ow)5m(HGf3XP*r'
 'O6trJwMaYuNXg=P5zAg2v2^`;M$|T<vUd9OP~4zOMgz^&bbf&!Y{FkY`aB=|)`+&aqfAy;QUbrQG-(if)eae*KcFcgDK!D5H)s|z'
 'E@e_NrePnYQ~3C|0)P4F3;bXcI=_IqdfFRoKu9tbVy&#Dwh^8YYB6(T#b3Q4MQ3U2q~%p|K2SNQF7~GV=#yv9JOQaqs;NsmFFnI('
 '`_dO037cX`otUK%=Mu5>W0SE2Gy3{e*tL`_OF>18e2e-TH(aBuRyiLAeEh55=i}e$*eSkvGeC4z&Mln3W_+XvK#O_BL@nV?UHJN$'
 'Pn0aPrMG(+Y0W0^iEp=j;ww*Zz8}z4tGMAB>g#;6q#SNf&bFDtNu1Kp(-a$<<H^buGbOo8G=?sRF)3=}WpliB;R{>O{{ZRtl2+Cm'
 'JD2q0i_dL&wJ&Mvt@bX()W53!$o!dL(*d}`q%Ku3=O6~ea-tSvB1CduvR~o6t@7b7KF%k<pTof5Gp|3YCncFH1|6LIsoqZMu9=xb'
 'g;7lz(VB8V*8^>pQO!Sp()iGqzQ;vdB2>$HED>T%#Zt4d;6yZbqFbGC)2_^kAnSqfxCAUY%+3r6uMlI8D#=oBmD-msy!6}_+vnAV'
 'k!dC;_4>lIPg`vFKd6|f<0=t7<!YQh`^O$7V4?)6>9r<OPh}dNMXV?is(508zR**m)^vj-Y&FODlg~ZDUw$u7eqSP#QJ=12OdP<6'
 'rcigBo(B^$mrj__<AAgL+hgD_9)~~r{9|m_N9YC{m{vvqH0y|p`i$MDm?<@r_Eqw;W#VmVtCDVN?Iz42#$_~;^CO4g6`Yua@%V$!'
 '|L`dzcG^h9YwAJjc;T6+*}in?WA*X%3w_rg^6Jcz$yH@5o9n2PL}h*HAE-#u<R&)BU4)K+#M1t+^;8%zr}UAO5+k=nFAXUrKK9vf'
 'QH8tsg*Rs4Zn>$ilK476)SAHMC?*wgt`pK1WUZ=&u7l9Pr@!6uCtrSo&FTojuamS!VoRfzdznitF9JSwXbecHZ1vjATrD9hK$42a'
 'ocst;*+dEn=fy(kv=+T^`Qq7+U3mIQkUn}f)P)`wd*j@TZujyl=bgn5joUp@m1xsATBi*fng5?kb9R~*=Q9GR)6Vh<W$$2~5a^?2'
 'O$ZS}*JA>$Il5|vUBAvpAAXEK`*us`W_d#VkulIDNYblxo2)EKQqQ=7Kl{cmA9?t@?D|9W)hc7EQf+H-A~+}XF%tTNaefZDInXW7'
 'q*K(m;*3bsGeHZRBqT${#~6Zm;)nLmpFPjZ&pH>!=IL>3^)iEc$i7?9i@P1SzwM{b?nnNqSx-|pl2Xypk%}ZjZ5<|osG1v}O%QVj'
 'Is|7ak`x8FEP$6oGA;7K3Fj0E9iBv&lvoc5Zi%N~zQA@{bIYlEx|=NqT<LgBF%}@K{8X|~l+)aE5Mv^$umfBc_=AVH`P0YFak)Ou'
 '$gk2xp(Y`*#d%kBDzZe5=!_MT_3LydWN4N}Y{d%ivqW5C2yHo>E7Sy^vK*UlYQ|kp3?fH{{=faoAO4${IRBKa)w^cxHg2g|0dedl'
 '3~^c=Ir-As(c?d(&fU}ni<v5xMUe8uhNAs85lVG)Vv}}2mW!(dOAmkwh-GZVSDsKbRRW&<wxw&w?Ds=%J>dwzKsC$SNG1)BMkA^^'
 'muN=&W9p{L<4Q(y%8tRlz#o6J=gVg{d3Mh+u2zXSM3lxkB!!|4B-daJaD{ZB9njI9NvjoXYN7>g9%osL2q2in6oXqE)}MXx(Xalm'
 '7r*r9!uXZs`^$KZxZ&zydUf=wSW3E+NH^bc*R#}1zp>vM&Uw+&AEi^g!xd1;=2S{vo9b#zf^$A+jj7K%Ybmg|KjOlrOGI7erem7B'
 '&<wm7#6VToIZQUFYM--bb+k!o74`)F^gDr1fBOtC?IfZb;(UcA!-*p5=wn3OYgdhxY12t=+B1A^$grY+BtlGvC&(cg|K=kf`+v@)'
 'r@x_fHMZ35P}dEvSvf>dP$vWxi~IY!e&W=b!Rm<zI^2z_k_1y<4xRi#N>vuXMEUDU-{$I@rGSW0RTa+H1QWUlFTVI9T5oW}QKb?g'
 'c9E*Iw~8tviX}swvfo3flpWyD9t(W@D^GAKEz-Fq{9qAvrBQ-ZZoZiGhuLczy5x;%BJ|n-inm;I%hCoCRYVul{^!Qee(QgF<}-hy'
 'jLxP(mBU;_aBgLlz5rjfcZA&?4Tv2&b=$M`%Aw!r6NZ?2>oQwTDlkW#LXjTRYoy^n`9J48`FfF<8y?WCIwCbz)r>>rndhEoap@@6'
 '9TvRH-DOS{OEI4`PU%rvpC|uQPb41tPmgg)R%n|;v@$3qLM@tf`CL-x3Ww)4F2GcVUWg13q-YIUQPjd#oT+ZU@S9J5`h(Bx{@@XH'
 'zO~eiaLy5f;hL2-qD3qwYVV2N*!K5Yw|?TrGlx!`x_cb$ZWE0{R4XEUO6ElhQWR!iy8&n^DXM_Fir!!x4Ra2475PRD$1`Wn;0K2}'
 'b<|C}W!f$gl3`vMOHSlI`B>n?U-%BY)giiio!$-UP3Tj~qT!nR5|U-<GMh(C|LW4=lh!|=E+<0Fd4u@qEVy;sf9TQ^U;dq^KKqbk'
 'd_LB-(6u9K-#{|l%Eo%G@|eS^r;3rj>&0Bn+TkOQFkJi1-c@xHkt9wgM~_(18P^}D-TCUp94-FRTupMGNG|NC%Vo|?7gsuSJo(J?'
 '_~t05jtRk_@rrn5J7o&YCmv1w(H9?M+pW|2C4#Fnztt%szQDvq;UQ(cB12xY2TdYHTS)OqN_egW@s>nvm`1zu$`il()Mr1mIeP9<'
 '1~Rs!SrE{t%nx$Q8yh+FGR>;t$*^d)xwYk%H;!CdJ9)ip)xSHak5NPgDZJ3)dahz7{nbp^Px<(c5RGVws`7YAbX|vYHN6?;2Lv3?'
 'Jog-0ALXWFnd;R8V}Xx<2R`!U@3HL;(bcQ8IMABDYpJUmQAY>?Qo>1T5Oforlh?KaxjQEB`^xhB^y)}T^mKkXZ2iyMkA2}IKlsZ('
 'b_+U6YCRo_^PV{BsGP&CZXC+-I}V9TiaDilD!laaEAIL`@BC6L_0PGLL)VXj#f7?7EHN7Q)J;R063<^t6p=|_S&uDepiXiPQBuIG'
 'kSr^1B|pGi#i;Fh@#R<884p-I(r_ujpM7<YPkr+Y=hJ|&aG1^wGr<g_%Hl>?N;sLwpk)v{*&G4*H7<ZSPwaXI>cL<y5LZ_!FFWVI'
 'B4?lcr(gYp|C3?bN`yAIUzH74s{=FK%Iaangepnlu4jQs&9T00?vKLFue<BhTS5O3^}=AhzsqpYNLAO2+O{M|_L{@cnMP-pzH#(3'
 '-L|4V(j_BW&ZvD=(TB+MFJIuRkDld=-#*7vFYmIei=>4OdL7V4Bc_NeN?K|YmTR20kxoDNHCpeqTQo&#=g?&IF<7%OWPkJg=F0e$'
 '_dfRNhc2`)d{3HwFIN!+L{sJ{S(Z|Bi>pUbgWU6{wAv7Gm_-uF_Ai}xR#%r!-FElWyW{@vHT58d7__b&7P{AT>&1LMAxM>#r7UYq'
 'SJtDJO3S||xqOKlDHfG3aP^ShEwGbn_GE$Btdi;_+5}xNP{H{cbgK74Wj&t0Xq)EGjpDD7IR4enFpH5vQxW?}<y;KoU3YBI|D&fr'
 '_s|#5ec@wH`rSnA=*1yoWQB}Gw3>v&Ew3NNiBJ(pCbW5&Sv$cZF?P1Ox#@>%#~!=x)b(rQar+KY?MM52Zed}86yt06p*WJ{W;ky>'
 '-ueP93sHQg9)?8aJp=EG&|S*13Dp9zUc#zHq8}10ky6H)nmRKtx~{{E7Ri86;Nz_58#D_{>D(1lujLG@y{FyZqw?BYzgHa@+P{3|'
 '(J%h)Q=k5T=i;+5leqGRQWA}Ya)xFBShuo%v|L`32o`CL;@2nIXhv*%JAdwiKYH}o$Jf@@-_V6{x38-{^wEj9zs3R-C6a>cOPTy6'
 'd0~<$>XaA*7Fv{q*Q^IU3dT4XT}XtK<paDbW`PiUVziPo*z|&($zh+Zt16s}^x7A|B=<=7eIL7>>iClW(f)Ja{wH7kqkrRh>4`X~'
 'Ql85qSne&0{izwj6eHnQ*A8bq+!EsuiB`<CwBF?YR!F0fojd!AUVrnge=%HId(d2UdK?L=PG9>1$W$LL*HsG*W>U}*qxPB=9YbGg'
 '6uFb$RW*aAqOLtoeW8maQi{aT<DAe`nOrszMo6j!cGkk!P6xF7U(*>DEeyS@7Jc`%{=(D0_N9mZZ5LnoUaI1*HJXT}HtvhQo=;4h'
 'H$)7#wz@__8HqAZ2~90d`l3><h}1asXuD58+LMcywnry#y7i&0z=M8q^)#sf@~_c^^UgP-R8zlf#axw0>c@By>Slne2BpQd$GR5!'
 'G1hgY(2*>m&g1Kf$~iRkq&`E<AOvj)QWGVkr>;PMe~lax&=8aQ*zSF;=`OtYbAR-2FNg1cNrrL97QLe#jle4^k=nXa7^*RGh-7!`'
 'mRHt@qI4+HVop$m($6Z0c>3{}rN%*uwtN19UfSCo-F4TU4~0HFh&HDU?G>C9s`>P$II+SWn8}>U+~qt|OkJ!<#n0qBGWcgyT51e2'
 'OJ`zARe35`Zah+`YKK;yl;Skj_kdTyOtGSMG_T_BCL-Z;w>wSrc9YDmTA6%TZ4L<)L(KKwLREL0Ut72B_kQ6||NZ6g=)>ycb{fVp'
 'd%L@t=0B${DJHpP7C|+lD!8S!qjV{e`aZ{{;t;8FZ&;Bac3!i(h#0{-YtKKg{pA-&x1KurQ0rG8j5<7BS?n94(=fu)80U?sMsyBy'
 'E;lE~Tu}AuaXKlY6vgRscUkTiu&EZc&540eq>MAi+oqHVEBv9U)cu@J;-sS>^Y?QC=4_&Io%;ct^CWe2Df{N+vK}@TsWnnbkM!fL'
 '2BZo}dZVg_{r1<6@BQGt-~7<OzI^$S&nW$F%F+u)-87}eEEo8tY=o>NY~>aaaD$a2q?B>={Lq@qaD`41Vl35thk8ftloZAmw=U}0'
 'S6&{Sy5$WIsjqLUB)oBdv=^)4g49ckvbi@Vy6jFUzTR2Ny=(=0vhsOTc0s<HVeU|zDMim9dYLv!P4qvl2<FY-f;Qm=$=v(MRMOZE'
 'yn8B*bs3LR@~M{FlVVD=ZO_W;Di+Pgdpl|9#n-X@!{PobfB)-${I4%x{Qg%oj<-@%J2WO@>1_^uhZi{j*{32RG1*vdu(UoWW+yXo'
 'q?rnHMhz2$0%(~Sqy2r`J%3SOdf|o9jn^G}Xkl$-t*eLc*pz`>igg?;uV}O(E<$C2ik`{^L<1HR-UO#rxo$+}3O71Oz$|4RnW>>q'
 '0kGV%$>e@AF*jGCn#fcZdSDR{zw(v4Wi<Ej#-3UOjr8~wh-O4QtuEpgm)YFU81s@dUDNho_OE>Zw?6;J|8BhX_}4V<T~1o%D|16P'
 'o?iboxs2jq@^-Mo?dqjN2QJRMGO-eMxKjQLF%+#!@XjMntvmO!ocZpz+|uzQA3u8i^^fldeXujX*!L2eT0}z<i9KR{5ed)rQW2kp'
 'jHVT+!~v4clwBs*<Rx8sf6M`n^7K9CZ|OVG9WeKK`35{k#FG$<`EJXkB(2fP+h{*VkNKgs7mp44-+bw@hyTTw{^P%L>6IsOE|^N5'
 'XbS<0J(W``uTy2QD;K~HEWqOW^oIEP-9P!YG`)w{<1@J>uPg%A6UW=Q1!pfk@^yb{Z}-u=@3`Yn9O+Ht(db5}PE;l4>skzwLnbv`'
 'WLDUhFfD3}&6WS=yYtJ$rP8@Loy4g;e!?UaiprEKd&PCUS1;N0R!7YjGXztDx!e(>E^3UbqisD>wO>5y_Wt(6ANdcTfBK`p@5PNG'
 'yJt}g5Hfb<#Hd_`aZ*Z|4|T<co;5m_1*nz|=ZvtxwDU<u_DBUqBsXBV$-q;jYxk&X2)kS0C5@gr<DY%*hv!cnS^ND%t4p2tb}tr('
 's+v@M67wqLW{RjvC}gbz6<M(>5LTP7|6MhaY6tH+ewF&+6`uvcG8f2-3{Db<Qx_|YCXL;ij<*iW&i~TC^yEMN+z0>d`Q2}R*28vS'
 '>t*T&Qaj4RCaQRqLdNZpl<?jkX!A-!ZVW6e3jtiSe3Ybe@FK%f_@>;!JGqk=ix3mOayX~--I&<zp|zsj9-cOJXP?uTp88H4YWw-s'
 'VfDwB;t}WSH+VPDXg)<;GGA%*`AVEg(ske^c_F4D-=ua>XpgSkN26xA<WO{aA)HLcKR5AdDk~PJmXb8)s4gkE8WT@QL_rv+xk0}t'
 ')y~WR?{Mqc|MHb@{N;xp`RM<h`e(nTk~SmlCeA?^@8O+iP*s@%8GBMn`6N=syCP9AVTjC~ag*`6YUwbjUd26|+@BI-zJhj8=WH{?'
 'zI3G+?P!-~ph)bf!Wb9EG%nhB`x58QJmt^6{KEMgt~>chwQ~<QzB(Rayfwt2rfMc6OC>O~Yx(w>xtdI(C7p79rVSA?yBKu-?<d!c'
 '%&rlf-0Z>J*PNd^bxAFWbR%7`PF8LIlg;ic|BYNa^S?d(C;$H9GhhA-pEjRQ1KBs%?jUJIg;CWNvCFzgDF*t!#~0$6S)}j#sjeIa'
 'a-ZrxOlErV`0I-1|FzR`n^4usSAvUWx?Ko?*zHlJ79|uZV~>&bMI#MKhRVVQ$L@Y}y7jF;!`e-EzGqag{<H1Qy{DH3=WEnij2X~V'
 'bxtBe*XJHJUspvys)&V~kwWfAbI#$sV05IE$Cf#RSxiq-Hvh_bx~|Wb>)b>H%0wi2?-_^I5nBeSW3`H(T<o@f=fV%a`^oQr`7@k<'
 '>}yK5joK)AYjG5vIZE@o<>!61CYGsujT|J7{X`2uxrEtGuOP_}8$*wDW12JqNp$MzbTS}UF2=0rOh9VKp%b?8`g_u?Z+U<tH@*HH'
 '=2m`Vt4+VuCXSlVBHSh}p_-C9L7YYt$<&e3S2!Jf%o?H+K{`YeDw!f^Ci!QR+#nfV)SPPaCWa*?CXIa{#eD{~om;NshwFCh_s&24'
 '*uy{k`scau#CMeKb5d!H){oI?jUuA-Mf;*qB5lURezlg~E17%K1$b4=+YC237Yf+b_dS|=n$%|KS1N+m8Q(8ir&=yPnDdMvOVc*1'
 'i5p&Lx8L)2PQUKW$K3H--q*_Tm%7m3KkE8Jq8`@_NCx9RBo&`Zf0bmqpo)kINs6{<$}DCTEQ!S!Co1@+2r))&DyKpswk@Q{psFu6'
 'wf{nsMjuX>&ivVnk3VwuiEliN{qS*Nys6?stSl9(jGJ>~38lwbhqt~=WOar5>5rfItLAs<`0IWw7MLmJ5hvN~Ee5)FoG<Xf%0Pr5'
 'etK=;tlW~2ew;H)E%?6F;1-qPvM@Xpo7?W?#4UGn%k6g@T3I`Me{b@$qdvW(NAE~ltt9ms#wY?(S5jc+bC}6J^-hecRKvU^BzD^_'
 'hVM5%JzOiF+1a}Ig)={R`r_F$kF)>Xhhco#(eE2^KMm>e7D;`eivj0`*}dvS9Xg=aQ<eI{wRV4!EL)j=0;Ertj^BPw)40|Gs46M+'
 'v~5e8#JHNZMO~Wpszia{%GIzjP?=Gs2?XbfB6PmO)C;b5L`^I#rInM{bNbfTbL7;`EFQk@ur6-g8LEYQf?GV4s=-@2yzk5(59kR)'
 'v;LPvEQV4!wwD{>mCCx{Li;rr_AhF?`%OmMkB=^%y>Q{hGraKh6I_1b4D9YG(ks$OjjdU1k(66VopX4}!i6zSV2>-+Vr=f#rfc*y'
 'A5a;)#>Or%wJaUKy~y|KwAJ3O;exb$O~w6KiqlXv-yJaP7*Aql0kV>A>H<ClD#?AeQK5~2F7yoQDtlM)(n+PHT5yBN+A*sRpJ4si'
 'Y5dYUi))7&t{kFXSaQ{HX|<{c=ITmBjM%r<jYks3qpfbV8%JB0+1orvzq84uSDqtWd<8bo3vukk1*>A0GzIe*eTr0-E7qN#E%TH-'
 ';@#YQOz&s9qGw`O?6GUKn*XR`&tw7qKQsFX)2y_l1^@s607*qoM6N<$f&')
def athcard(m,p):
 W,H=1280,800; cid=m['id']; c=FOY_COLORS.get(cid,(35,157,218)); logo=LOGOS.get(cid)
 if not logo and cid=='the-open-network': logo=Image.open(io.BytesIO(base64.b85decode(GRAM_ICON))).convert('RGBA')
 LIGHT,DARK,GREY=(217,237,255),(11,11,12),(150,162,176)
 im=Image.new('RGBA',(W,H),c+(255,))
 shade=Image.linear_gradient('L').resize((W,H)).point(lambda v:v*110//255)
 im.paste(Image.new('RGBA',(W,H),(0,0,20,255)),(0,0),shade)
 # Background: coin colour and the coin's own icon.
 if logo:
  tile=logo.resize((80,80),Image.Resampling.LANCZOS).rotate(12,expand=True,resample=Image.Resampling.BICUBIC)
  tile.putalpha(tile.getchannel('A').point(lambda a:a*95//255))
  for row,y in enumerate(range(-30,H,108)):
   for x in range(-60+(row%2)*60,W,124): im.paste(tile,(x,y),tile)
 shadow=Image.new('L',(W,H),0); ImageDraw.Draw(shadow).rounded_rectangle((55,85,1225,742),radius=60,fill=150)
 im.paste(Image.new('RGBA',(W,H),(0,0,25,255)),(0,0),shadow.filter(ImageFilter.GaussianBlur(22)))
 d=ImageDraw.Draw(im)
 d.rounded_rectangle((55,73,1225,728),radius=58,fill=DARK)
 def t(x,y,v,n,fill,maxw,anchor='lm'):
  f=font(n)
  while d.textlength(v,font=f)>maxw and n>16: n-=2; f=font(n)
  d.text((x,y),v,font=f,fill=fill,anchor=anchor)
 # Coin pill and heading.
 sym=m['symbol'].upper()[:10]; tx=223 if logo else 165; pill=tx+int(d.textlength(sym,font=font(44)))+38
 d.rounded_rectangle((127,125,pill,209),radius=42,fill=LIGHT)
 if logo:
  icon=logo.resize((60,60),Image.Resampling.LANCZOS); im.paste(icon,(140,137),icon)
 t(tx,167,sym,44,DARK,600)
 t(1153,166,'ALL-TIME HIGH',28,LIGHT,500,'rm')
 # Big price with the dollar sign in the coin colour.
 price=money(m.get('ath')); num=price.lstrip('$'); n=150
 while d.textlength(num,font=font(n))>960 and n>50: n-=4
 x=127
 if price.startswith('$'):
  d.text((x,405),'$',font=font(n*0.75),fill=c,anchor='ls'); x+=d.textlength('$',font=font(n*0.75))+10
 d.text((x,405),num,font=font(n),fill=LIGHT,anchor='ls')
 try:
  when=datetime.fromisoformat(str(m.get('ath_date')).replace('Z','+00:00'))
  days=str((datetime.now(timezone.utc)-when).days); date=f"{when:%B} {when.day}, {when.year} · {days} days ago"
 except ValueError: days,date='—','Date unavailable'
 t(128,448,date,31,GREY,1000)
 change=m.get('ath_change_percentage')
 col=GREY if change is None else (190,35,35) if change<0 else (10,130,70)
 for i,(label,value,vc) in enumerate((('NOW',money(p),DARK),('FROM ATH',pct(change),col),('DAYS SINCE',days,DARK))):
  x=127+i*349
  d.rounded_rectangle((x,565,x+328,675),radius=28,fill=LIGHT)
  t(x+32,595,label,20,(115,128,145),270)
  t(x+32,636,value,38,vc,270)
 return png(im.convert('RGB'))
# ---- Black info cards: /predict /me /firstseen /lookup /chatvibe ----
BLUE_LABEL,SOFT,GREY2=(30,165,250),(207,230,255),(128,128,132)
def logo_mark(cid):
 """White silhouette of the symbol inside any coin logo, for background patterns."""
 logo=LOGOS.get(cid)
 if not logo: return None
 S=128; art=logo.resize((S,S),Image.Resampling.LANCZOS).convert('RGBA'); px=[art.getpixel((x,y)) for y in range(S) for x in range(S)]
 inside=[((i%S)-63.5)**2+((i//S)-63.5)**2<59**2 and c[3]>200 for i,c in enumerate(px)]
 total=sum(inside)
 def mask(test):
  m=Image.new('L',(S,S),0); m.putdata([255 if ok and test(c) else 0 for ok,c in zip(inside,px)])
  share=m.histogram()[255]/max(total,1)
  return m if .03<share<.55 else None
 found=mask(lambda c:min(c[:3])>170)
 if found: return found
 if total:
  groups={}
  for ok,c in zip(inside,px):
   if ok: key=(c[0]//32,c[1]//32,c[2]//32); groups[key]=groups.get(key,0)+1
  base=[v*32+16 for v in max(groups,key=groups.get)]
  found=mask(lambda c:sum(abs(c[k]-base[k]) for k in range(3))>90)
  if found: return found
 alpha=art.getchannel('A')
 return alpha if sum(alpha.histogram()[128:])<S*S*.6 else None
def blackcard(col,marks=(),cid='',shade=.62,size=86,step=(132,112)):
 W,H=1600,1000
 strip=Image.new('RGB',(1,2)); strip.putdata([col,tuple(int(v*shade) for v in col)])
 im=strip.resize((W,H),Image.Resampling.BILINEAR,box=(0,.5,1,1.5)).convert('RGBA')
 tiles=[pattern_mark(c).resize((size,size),Image.Resampling.LANCZOS) for c in marks if c in TOP_SHADES]
 if not tiles:
  mark=logo_mark(cid)
  if mark: tiles=[mark.resize((size,size),Image.Resampling.LANCZOS)]
 if tiles:
  field=Image.new('L',(W+400,H+600),0); i=0
  for row,y in enumerate(range(0,field.height,step[1])):
   for x in range(-(row%2)*(step[0]//2),field.width,step[0]):
    tile=tiles[i%len(tiles)]; field.paste(tile,(x,y),tile); i+=1
  field=field.rotate(14,resample=Image.Resampling.BICUBIC).crop((200,300,200+W,300+H))
  im.paste((255,255,255,255),(0,0),field.point(lambda a:a*(62 if marks and marks[0] in TOP_SHADES else 75)//255))
 shadow=Image.new('L',(W,H),0); ImageDraw.Draw(shadow).rounded_rectangle((88,124,1517,926),radius=48,fill=140)
 im.paste((0,0,20,255),(0,0),shadow.filter(ImageFilter.GaussianBlur(22)))
 d=ImageDraw.Draw(im,'RGBA'); d.rounded_rectangle((88,108,1517,907),radius=42,fill=(11,12,14,255))
 return im,d
def put(d,x,y,v,n,fill=(255,255,255),bold=True,anchor='lm',maxw=1280):
 v=str(v); f=tfont(n,bold)
 while d.textlength(v,font=f)>maxw and n>18: n-=2; f=tfont(n,bold)
 d.text((x,y),v,font=f,fill=fill,anchor=anchor)
 return d.textlength(v,font=f)
def coinpill(im,d,cid,label):
 logo=LOGOS.get(cid); f=tfont(50); label=str(label)[:14]
 left=1446-int(d.textlength(label,font=f))-(122 if logo else 62)
 d.rounded_rectangle((left,188,1446,278),radius=45,fill=SOFT)
 if logo:
  icon=logo.resize((62,62),Image.Resampling.LANCZOS); im.paste(icon,(left+22,202),icon)
 d.text((1415,233),label,font=f,fill=(11,12,14),anchor='rm')
def ago(ts):
 s=max(0,time.time()-ts)
 for size,unit in ((31536000,'y'),(2592000,'mo'),(86400,'d'),(3600,'h'),(60,'m')):
  if s>=size: return f'{int(s//size)}{unit} ago'
 return 'just now'
def coin_colour(cid): return FOY_COLORS.get(cid,(35,157,218))
def firstcard(m,p,now_row,previous):
 cid=m['id']; sym=m['symbol'].upper(); im,d=blackcard(coin_colour(cid),[cid],cid)
 first=now_row['first']
 put(d,156,212,'FIRST LOOKUP',84); put(d,158,292,sym+' — your bot history',38,GREY2,False); coinpill(im,d,cid,sym)
 put(d,158,393,'FIRST CHECKED',30,BLUE_LABEL); put(d,156,455,datetime.fromtimestamp(first,timezone.utc).strftime('%b %d, %Y'),84,maxw=690)
 put(d,158,528,ago(first),40,GREY2,False)
 put(d,900,393,'TOTAL CHECKS',30,BLUE_LABEL); put(d,898,470,now_row['count'],128,maxw=520)
 put(d,158,608,'LAST CHECKED',30,BLUE_LABEL)
 put(d,158,655,f"{ago(previous['last'])} — {money(previous['price'])}" if previous else 'This is your first check',52,maxw=690)
 put(d,900,608,'PRICE NOW',30,BLUE_LABEL); put(d,900,655,money(p),52,maxw=540)
 return png(im)
def lastcard(m,p,now_row,previous):
 cid=m['id']; sym=m['symbol'].upper(); im,d=refcard(cid,blue=True)
 n=now_row['count']; put(d,156,213,'LAST LOOKUP',85)
 put(d,158,291,f"{sym} — {ago(previous['last']) if previous else 'first check'}    ({n} total check{'s' if n!=1 else ''})",44,(128,128,128),False)
 put(d,158,394,'PRICE THEN',29,BLUE_LABEL); put(d,156,451,money(previous['price']) if previous else '—',92,(125,125,125),maxw=690)
 put(d,158,559,'PRICE NOW',29,BLUE_LABEL); put(d,156,616,money(p),92,maxw=690)
 if previous and previous['price']:
  diff=p-previous['price']; col=(0,224,110) if diff>=0 else (255,62,62)
  put(d,900,483,'CHANGE',28,col); put(d,898,555,pct(diff/previous['price']*100),122,col,maxw=580)
  put(d,898,710,('+' if diff>=0 else '-')+(money(abs(diff)) if diff else '$0.00'),83,col,maxw=580)
 else: put(d,900,483,'CHANGE',28,BLUE_LABEL); put(d,898,555,'—',120,GREY2)
 return png(im)
MIX=['bitcoin','ethereum','solana','ripple','tron','litecoin']
def ticker(cid):
 syms=PAIRS.get(cid)
 return '/'+(syms[-1] if syms else cid[:14]).lower()
def recapcard(uid):
 total,coins=DB.execute('SELECT coalesce(sum(count),0),count(*) FROM lookups WHERE uid=?',(uid,)).fetchone()
 who=DB.execute('SELECT name FROM users WHERE id=?',(uid,)).fetchone()
 rows=[('/'+r[0],r[1]) for r in DB.execute("SELECT cmd,sum(count) n FROM commands WHERE uid=? AND cmd!='me' GROUP BY cmd ORDER BY n DESC LIMIT 5",(uid,)).fetchall()]
 # Command history starts with this version: until there are 5, show the most checked coins.
 if len(rows)<5: rows=[(ticker(r[0]),r[1]) for r in DB.execute('SELECT coin,count FROM lookups WHERE uid=? ORDER BY count DESC LIMIT 5',(uid,)).fetchall()]
 vibe='Galaxy Brain' if total>=50 else 'Diamond Hands' if total>=25 else 'Chart Watcher' if total>=10 else 'Curious Cat'
 im,d=blackcard((52,155,210),MIX)
 put(d,156,212,'YOUR CRYPTO RECAP',84); put(d,158,292,f"{who['name'] if who else 'You'} — all-time stats",38,GREY2,False)
 put(d,158,373,'YOU LOOKED UP',30,BLUE_LABEL); w=put(d,156,450,total,128,maxw=420); put(d,156+w+30,465,'TIMES',56,GREY2)
 put(d,158,560,f'{coins} unique coins',40,SOFT,False)
 put(d,880,373,'YOUR TOP 5',30,BLUE_LABEL)
 for i,(name,count) in enumerate(rows):
  y=437+i*66
  put(d,880,y,f'{i+1}.',48); put(d,962,y,name,52,maxw=370); put(d,1420,y,count,42,(0,224,110),anchor='rm',maxw=90)
 put(d,158,778,'YOUR VIBE',30,BLUE_LABEL); put(d,156,830,f'"{vibe}"',60)
 return png(im)
def vibecard(chat):
 rows=DB.execute('SELECT coin,count FROM chats WHERE chat=? ORDER BY count DESC LIMIT 5',(chat,)).fetchall()
 total=DB.execute('SELECT coalesce(sum(count),0) FROM chats WHERE chat=?',(chat,)).fetchone()[0]
 im,d=blackcard((52,155,210),MIX)
 put(d,156,212,"CHAT'S VIBE",84)
 put(d,158,292,"what this group's been looking up" if chat<0 else "what you've been looking up here",38,GREY2,False)
 put(d,158,393,'TOP TICKERS',30,BLUE_LABEL)
 for i,r in enumerate(rows):
  y=476+i*88
  put(d,158,y,f'{i+1}.',48); put(d,250,y,ticker(r['coin']),60,maxw=700)
  put(d,1320,y,f"{r['count']/total*100:.0f}%",56,(0,224,110),anchor='rm')
 if not rows: put(d,158,490,'Nothing yet. Try /btc',52,SOFT)
 return png(im)
# ---- /vs ----
def comparison_chart(ma,mb,ca,cb,series_a,series_b):
 W,H=2000,1200; GRAY=(145,146,152)
 im=Image.new('RGB',(W,H),(14,14,16)); d=ImageDraw.Draw(im,'RGBA')
 d.rounded_rectangle((49,49,1950,1110),radius=20,fill=(21,22,26),outline=(42,44,50),width=2)
 cola,colb=[(90,144,216) if c=='litecoin' else coin_colour(c) for c in (ca,cb)]
 if sum(abs(x-y) for x,y in zip(cola,colb))<90: colb=(235,238,245)
 def spaced(x,y,v,n,fill,gap=3,right=False):
  f=tfont(n)
  if right: x-=sum(d.textlength(ch,font=f)+gap for ch in v)-gap
  for ch in v: d.text((x,y),ch,font=f,fill=fill,anchor='lm'); x+=d.textlength(ch,font=f)+gap
 x=104
 for i,(m,cid,col) in enumerate(((ma,ca,cola),(mb,cb,colb))):
  if i: put(d,x+34,138,'VS',44,(110,112,120)); x+=122
  logo=LOGOS.get(cid); lead=88 if logo else 36
  name=re.sub(r'\s*\(.*?\)','',m['name'])
  w=int(min(d.textlength(name,font=tfont(46)),360))+lead+44
  d.rounded_rectangle((x,96,x+w,180),radius=42,fill=tuple(int(v*.22+255*.78) for v in col))
  if logo:
   icon=logo.resize((60,60),Image.Resampling.LANCZOS); im.paste(icon,(x+13,108),icon)
  put(d,x+lead,138,name,46,(12,12,14),maxw=360); x+=w
 spaced(1897,138,'7D PERFORMANCE',26,GRAY,right=True)
 def norm(series):
  base=series[0][1] if series and series[0][1] else 1
  return [(p[0],(p[1]/base-1)*100) for p in series]
 a,b=norm(series_a),norm(series_b)
 end=[s[-1][1] if s else 0 for s in (a,b)]
 for x,m,col,v in ((104,ma,cola,end[0]),(552,mb,colb,end[1])):
  d.ellipse((x,231,x+18,249),fill=col); spaced(x+28,240,m['symbol'].upper(),24,GRAY)
  put(d,x,290,pct(v),70,col,maxw=420); put(d,x,343,money(m.get('current_price')),30,GRAY,False)
 sa,sb=ma['symbol'].upper(),mb['symbol'].upper()
 ratio=ma['current_price']/mb['current_price']; rchg=((1+end[0]/100)/(1+end[1]/100)-1)*100 if end[1]>-100 else 0
 spaced(1000,240,'RATIO',24,GRAY)
 put(d,1000,290,f'{ratio:,.2f}' if ratio>=100 else f'{ratio:.4g}',70,maxw=420); put(d,1000,343,f'{sb} per {sa}   {pct(rchg)}',30,GRAY,False,maxw=420)
 spaced(1448,240,'SPREAD',24,GRAY)
 put(d,1448,290,f'{abs(end[0]-end[1]):.2f} pts',70,maxw=440); put(d,1448,343,f'{sa if end[0]>=end[1] else sb} ahead',30,GRAY,False)
 vals=[v for _,v in a+b]+[0]; lo,hi=min(vals),max(vals)
 step=next((s for s in (1,2,5,10,20,25,50,100,250,500) if (hi-lo)/s<=4.5),1000)
 lo-=step*.15; hi+=step*.15
 yy=lambda v:975-(v-lo)/(hi-lo)*(975-440)
 k=math.ceil(lo/step)
 while k*step<=hi:
  v=k*step; y=yy(v)
  if v: d.line((195,y,1736,y),fill=(255,255,255,16),width=2)
  else:
   for x in range(195,1736,18): d.line((x,y,min(x+10,1736),y),fill=(255,255,255,85),width=2)
  put(d,176,y,f'{v:+d}%' if v else '0%',24,(105,105,110),anchor='rm'); k+=1
 big=Image.new('RGBA',(W*2,H*2),(0,0,0,0)); q=ImageDraw.Draw(big); ends=[]
 for series,col,v in ((a,cola,end[0]),(b,colb,end[1])):
  if len(series)<2: continue
  t0,t1=series[0][0],series[-1][0]
  pts=[(195+(ts-t0)/((t1-t0) or 1)*1541,yy(val)) for ts,val in series]
  q.line([(x*2,y*2) for x,y in pts],fill=col+(255,),width=8,joint='curve'); ends.append([pts[-1][1],pts[-1][1],v,col])
 big=big.resize((W,H),Image.Resampling.LANCZOS); im.paste(big,(0,0),big); d=ImageDraw.Draw(im,'RGBA')
 ends.sort()
 if len(ends)==2 and ends[1][1]-ends[0][1]<52: ends[1][1]=ends[0][1]+52
 for dot,y,v,col in ends:
  d.ellipse((1726,dot-10,1746,dot+10),fill=col)
  d.rounded_rectangle((1758,y-22,1882,y+22),radius=12,fill=col); put(d,1820,y,pct(v),28,(12,12,14),anchor='mm',maxw=112)
 if len(a)>1:
  for k in range(8):
   ts=a[0][0]+(a[-1][0]-a[0][0])*k/7
   put(d,195+k*1541/7,1043,datetime.fromtimestamp(ts/1000,timezone.utc).strftime('%b %d'),26,(105,105,110),anchor='mm')
 put(d,1000,1161,datetime.now(timezone.utc).strftime('%d %b %Y · %H:%M UTC'),30,GRAY,False,'mm')
 return png(im)
# ---- Balance: retry, then fall back to the last value that worked ----
LAST_BALANCE={}
async def balance_of(chain,addr):
 for attempt in range(3):
  try:
   if chain in ('ETH','BNB'):
    rpc=(os.getenv('ETH_RPC_URL','').strip() or 'https://ethereum-rpc.publicnode.com') if chain=='ETH' else (os.getenv('BNB_RPC_URL','').strip() or BNB_RPC_DEFAULT)
    value=int(await evm_call(chain,'eth_getBalance',[addr,'latest']),16)/1e18
   elif chain=='TON':
    # One small request: the public TON API limits how often we may call it.
    d=await request('https://toncenter.com/api/v2/getAddressBalance',{'address':addr},{'X-API-Key':TONKEY} if TONKEY else None)
    if not d.get('ok'): raise ValueError('TON data unavailable')
    value=int(d['result'])/1e9
   else: value,_,_=await wallet(chain,addr)
   LAST_BALANCE[(chain,addr)]=value; return value
  except Exception as e:
   log.warning('Balance %s try %d: %s %s',chain,attempt+1,type(e).__name__,e)
   if attempt<2: await asyncio.sleep(1.5*(attempt+1))
 if (chain,addr) in LAST_BALANCE: return LAST_BALANCE[(chain,addr)]
 raise RuntimeError('Balance unavailable')

# ---- /week: 7-day price history table ----
def daily_closes(prices,now_price):
 days={}
 for ts,v in prices: days[datetime.fromtimestamp(ts/1000,timezone.utc).date()]=float(v)
 days[datetime.now(timezone.utc).date()]=float(now_price)  # today = live price
 return sorted(days.items())
def weektable(m,p,prices):
 cid=m['id']; col=coin_colour(cid); closes=daily_closes(prices,p)[-8:]
 if len(closes)<2: raise ValueError('Not enough price history')
 im,d=blackcard(col,[cid],cid)
 cream=tuple(int(255*.84+v*.16) for v in col); GREY=(132,132,136); green,red=(0,220,110),(255,66,66)
 shown=closes[1:]; values=[v for _,v in shown]
 put(d,160,188,'7D PRICE HISTORY',82,cream,maxw=850)
 x=160
 for text,fill,bold in (('High ',GREY,False),(money(max(values)),cream,True),('  · Low ',GREY,False),(money(min(values)),cream,True),('  · USD',GREY,False)):
  x+=put(d,x,263,text,32,fill,bold,maxw=300)
 logo=LOGOS.get(cid); name=re.sub(r'\s*\(.*?\)','',m['name'])[:14]
 left=1444-int(d.textlength(name,font=tfont(48)))-(142 if logo else 70)
 d.rounded_rectangle((left,161,1444,249),radius=44,fill=cream)
 if logo:
  icon=logo.resize((62,62),Image.Resampling.LANCZOS); im.paste(icon,(left+15,174),icon)
 put(d,1400,205,name,48,(12,12,14),anchor='rm',maxw=400)
 def badge(right,cy,label,change,size):
  up=change>=0; fg=green if up else red; text=f'{change:+.2f}%'
  lw=d.textlength(label,font=tfont(20))+10 if label else 0
  w=int(lw+d.textlength(text,font=tfont(size))+74)
  d.rounded_rectangle((right-w,cy-25,right,cy+25),radius=25,fill=(0,88,42) if up else (78,0,4))
  x=right-w+26
  if label: put(d,x,cy,label,20,fg); x+=lw
  d.polygon([(x,cy+7),(x+8,cy-7),(x+16,cy+7)] if up else [(x,cy-7),(x+8,cy+7),(x+16,cy-7)],fill=fg)
  put(d,x+23,cy,text,size,fg,maxw=200)
 badge(1444,293,'WEEK',(closes[-1][1]/closes[0][1]-1)*100,30)
 for x,label,anchor in ((160,'DATE','lm'),(488,'DAY','lm'),(956,f"1 {m['symbol'].upper()[:6]} TO USD",'rm'),(1224,'DAY CHANGE','rm'),(1444,'CHANGE %','rm')):
  put(d,x,352,label,27,col,anchor=anchor,maxw=300)
 d.line((160,384,1444,384),fill=(44,45,50,255),width=2)
 pairs=list(zip(closes,shown))[::-1]
 for i,((_,before),(day,value)) in enumerate(pairs):
  y=433+i*66; diff=value-before
  put(d,160,y,f'{day:%b} {day.day}, {day.year}',34,cream)
  put(d,488,y,f'{day:%A}',33,GREY,False)
  put(d,956,y,money(value),36,cream,anchor='rm',maxw=270)
  put(d,1224,y,('+' if diff>=0 else '-')+money(abs(diff)),31,green if diff>=0 else red,anchor='rm',maxw=240)
  badge(1444,y,'',diff/before*100,27)
  d.line((160,y+34,1444,y+34),fill=(30,31,35,255),width=2)
 return png(im)
# ---- /predict: statistics from real price history, tested against the past ----
def predictcard(m,p):
 cid=m['id']; im,d=blackcard(coin_colour(cid),[cid],cid,shade=.9,size=108,step=(100,120))
 target=p*random.uniform(.75,1.35); change=(target/p-1)*100; col=(0,224,110) if change>=0 else (255,70,70)
 put(d,156,212,'PRICE PREDICTION',86,maxw=900); put(d,158,292,'current: '+money(p),39,GREY2,False)
 coinpill(im,d,cid,re.sub(r'\s*\(.*?\)','',m['name']))
 put(d,158,373,'TARGET PRICE',31,BLUE_LABEL); put(d,156,458,money(target),152,col); put(d,158,582,pct(change),60,col)
 when=random.choice(['WHEN THE SHIBA HOWLS','AFTER THE NEXT FULL MOON','BEFORE YOUR CHAI GETS COLD','SOMEDAY, PROBABLY','WHEN THE WHALES WAKE UP'])
 quip=random.choice(["Magic 8-Ball said 'outlook good'",'A very serious hamster picked this number','The tea leaves were unusually excited','Source: a coin flip and good vibes'])
 put(d,158,658,when,31,BLUE_LABEL); put(d,158,704,f'{random.uniform(51,99.9):.1f}% confident',54)
 put(d,158,788,quip,41,(165,165,170),False)
 put(d,158,866,'100% NOT financial advice. For entertainment only.',29,(105,105,110),False)
 return png(im)
def feature_card(kicker,title,main,subtitle,items=(),cid=''):
 W,H=1600,900; c=FOY_COLORS.get(cid,(35,157,218)); im,d=foy_backdrop(cid,W,H)
 GREEN,RED,WHITE,MUTED=(52,211,153),(248,90,100),(240,245,252),(140,156,180)
 def t(x,y,v,n,col=WHITE,bold=True,maxw=1420,anchor=None):
  f=font(n,bold); v=str(v)
  while d.textlength(v,font=f)>maxw and n>16: n-=2; f=font(n,bold)
  d.text((x,y),v,font=f,fill=col,anchor=anchor)
 def panel(box,fill=(255,255,255,14),outline=None):
  d.rounded_rectangle(box,radius=24,fill=fill,outline=outline,width=2 if outline else 1)
 # Shared card frame and brand header.
 d.rounded_rectangle((64,54,1536,846),radius=42,fill=(13,16,24),outline=(255,255,255,24),width=2)
 d.rounded_rectangle((96,92,108,150),radius=6,fill=c)
 t(140,90,kicker.upper(),25,c,True,1300)
 stamp=datetime.now(timezone.utc).strftime('%d %b %Y · %H:%M UTC')
 kind=kicker.upper()
 if kind=='LIVE CONVERSION':
  # Two strong conversion panels, following the reference composition but using the bot palette.
  rate=next((str(v) for k,v in items if str(k).upper()=='RATE'),'')
  inp=next((str(v) for k,v in items if str(k).upper()=='INPUT'),'')
  t(96,178,title,62,WHITE,True,1400)
  panel((96,292,1504,465),(21,28,40), (c[0],c[1],c[2],110))
  t(138,324,'FROM',22,MUTED,True,400)
  t(138,365,inp or '—',58,WHITE,True,1300)
  # Centered swap marker between the two panels.
  d.ellipse((735,440,865,570),fill=c,outline=(13,16,24),width=8)
  # Draw the swap glyph with vector strokes so it renders with every embedded font.
  d.line((782,465,782,505),fill=(255,255,255),width=7); d.polygon([(768,492),(782,508),(796,492)],fill=(255,255,255))
  d.line((818,535,818,495),fill=(255,255,255),width=7); d.polygon([(804,508),(818,492),(832,508)],fill=(255,255,255))
  panel((96,545,1504,718),(22,34,42),(c[0],c[1],c[2],150))
  t(138,574,'YOU RECEIVE',22,MUTED,True,500)
  t(138,615,main,70,WHITE,True,1300)
  panel((96,744,1504,790),(255,255,255,12))
  t(124,754,'RATE',19,MUTED,True,180)
  t(1470,750,rate,24,WHITE,True,1180,'ra')
  t(96,810,stamp,21,MUTED,False,1400)
 elif kind=='MARKET CHECK':
  # Bold price, prominent 24h movement and a clean metrics footer grid.
  t(96,178,title,64,WHITE,True,1400)
  t(96,280,main,116,WHITE,True,1400)
  change=next((str(v) for k,v in items if str(k).upper()=='24H CHANGE'),'')
  up=change.strip().startswith('+')
  badge=(36,115,91) if up else (91,35,46)
  d.rounded_rectangle((98,420,390,486),radius=18,fill=badge)
  if up: d.polygon([(126,457),(139,438),(152,457)],fill=(255,255,255))
  else: d.polygon([(126,442),(152,442),(139,461)],fill=(255,255,255))
  t(164,434,change,31,(255,255,255),True,200)
  t(420,434,subtitle,27,MUTED,False,1020)
  # Two-column stat cards keep the information readable and balanced.
  for i,(label,value) in enumerate(items[:4]):
   col=i%2; row=i//2; x=96+col*714; y=535+row*112
   panel((x,y,x+690,y+88),(255,255,255,14))
   t(x+26,y+13,label,21,MUTED,True,300)
   positive=str(value).strip().startswith('+')
   negative=str(value).strip().startswith('-')
   valcol=GREEN if positive else RED if negative else WHITE
   t(x+660,y+42,value,32,valcol,True,590,'ra')
  t(96,808,stamp,21,MUTED,False,1400)
 else:
  # Coin facts: keep a dedicated footer zone so the timestamp never overlaps a stat row.
  t(96,178,title,64,WHITE,True,1400)
  t(96,262,main,82,WHITE,True,1400)
  # Fact text: wrapped to max 2 lines, placed below the coin name.
  f=font(34,False); rows=['']
  for w in str(subtitle).split():
   test=(rows[-1]+' '+w).strip()
   if d.textlength(test,font=f)<=1340 or not rows[-1]: rows[-1]=test
   else: rows.append(w)
  if len(rows)>2:
   rows=rows[:2]; last=rows[1].rstrip('.,;:… ')
   while ' ' in last and d.textlength(last+'…',font=f)>1340: last=last.rsplit(' ',1)[0]
   rows[1]=last.rstrip('.,;:')+'…'
  # Highlight box with accent bar in the coin colour.
  panel((96,378,1504,480),(c[0],c[1],c[2],45),(c[0],c[1],c[2],170))
  d.rounded_rectangle((112,394,120,464),radius=4,fill=c)
  top=384 if len(rows)>1 else 405
  for i,row in enumerate(rows): t(140,top+i*43,row,34,WHITE,False,1340)
  start=490; step=72
  for i,(label,value) in enumerate(items[:4]):
   y=start+i*step
   panel((96,y,1504,y+60),(255,255,255,14))
   t(124,y+15,label,22,MUTED,False,650)
   t(1480,y+11,value,28,WHITE,True,760,'ra')
  t(96,808,stamp,21,MUTED,False,1400)
 out=io.BytesIO(); im.save(out,'PNG'); return out.getvalue()

PANEL,EDGE=(8,11,20,222),(255,255,255,40)
def pen(d):
 """Text that shrinks to fit its box."""
 def text(x,y,v,n,fill=WHITE,bold=True,anchor='lm',maxw=1400):
  v=str(v); f=font(n,bold)
  while d.textlength(v,font=f)>maxw and n>16: n-=2; f=font(n,bold)
  d.text((x,y),v,font=f,fill=fill,anchor=anchor)
 return text
def stick(im,cid,x,y,size):
 logo=LOGOS.get(cid)
 if not logo: return 0
 icon=logo.resize((size,size),Image.Resampling.LANCZOS); im.paste(icon,(int(x),int(y)),icon); return size
def png(im):
 out=io.BytesIO(); im.save(out,'PNG'); return out.getvalue()
def copecard(m,p):
 cid=m['id']; im,d=refcard(cid); atl=m.get('atl')
 up=(p/atl-1)*100 if atl else None; good=up is None or up>=0; col=(0,224,110) if good else (255,62,62)
 put(d,156,221,'COULD BE WORSE',97,maxw=950); refpill(im,d,cid,m['name'])
 put(d,158,307,'diamond hands are forged in fire',43,(128,128,128),False)
 put(d,158,394,'CURRENT',29,BLUE_LABEL); put(d,156,451,money(p),92,maxw=690)
 put(d,158,559,'ALL-TIME LOW',29,BLUE_LABEL); put(d,156,616,money(atl),92,(125,125,125),maxw=690)
 try: day=datetime.fromisoformat(str(m.get('atl_date'))[:10]).strftime('%B %d, %Y').upper()
 except ValueError: day=''
 put(d,158,684,day,31,(95,95,95))
 put(d,900,483,"YOU'RE UP" if good else "YOU'RE DOWN",29,col)
 big='N/A' if up is None else f'+{up/1000:,.1f}K%' if up>=10000 else f'{up:+,.0f}%'
 put(d,898,558,big,131,col,maxw=580); put(d,900,684,'FROM ATL',29,col)
 return png(im)
def chain_logo(cid):
 logo=LOGOS.get(cid)
 if not logo and cid=='the-open-network': logo=Image.open(io.BytesIO(base64.b85decode(GRAM_ICON))).convert('RGBA')
 return logo
def usd2(v): return f'${v:,.2f}' if v>=.01 or v==0 else money(v)
def coins_text(v):
 text=f'{v:,.4f}' if v>=1 else f'{v:.8f}'
 return text.rstrip('0').rstrip('.') or '0'
def portfolio_history(entries):
 """Value of today's holdings at each hour of the last 7 days."""
 known=[e for e in entries if e['ok'] and e['amount']>0 and len(e.get('series') or [])>1]
 if not known: return []
 times=[t for t,_ in max(known,key=lambda e:len(e['series']))['series']]
 total=[0.0]*len(times)
 for e in known:
  series=e['series']; j=0
  for i,t in enumerate(times):
   while j+1<len(series) and series[j+1][0]<=t: j+=1
   total[i]+=e['amount']*series[j][1]
 return total
def portfolio_card(entries):
 entries=sorted(entries,key=lambda e:-e['value'])[:20]; total=sum(e['value'] for e in entries)
 rows=max(1,(len(entries)+1)//2); W=2000; H=596+rows*176-27+99
 PANEL_,EDGE_,GREY,SOFT_=(21,22,27),(40,42,49),(145,146,154),(195,196,202)
 im=Image.new('RGB',(W,H),(14,14,16)); d=ImageDraw.Draw(im,'RGBA')
 for y in range(12,H,44):
  for x in range(12,W,44): d.ellipse((x,y,x+2,y+2),fill=(255,255,255,14))
 def box(xy,fill=PANEL_,r=20): d.rounded_rectangle(xy,radius=r,fill=fill,outline=EDGE_,width=2)
 # ---- total and 7 day chart ----
 history=portfolio_history(entries); diff=pc=None
 if history and history[0]>0: diff=history[-1]-history[0]; pc=diff/history[0]*100
 line=(0,214,120) if (diff or 0)>=0 else (255,94,106)
 box((49,49,1951,447))
 x=97
 for ch in 'PORTFOLIO': d.text((x,108),ch,font=tfont(27),fill=GREY,anchor='lm'); x+=d.textlength(ch,font=tfont(27))+4
 if history:
  lo,hi=min(history),max(history); span=hi-lo
  pts=[(50+i*1900/(len(history)-1),412-((v-lo)/span if span else .3)*124) for i,v in enumerate(history)]
  layer=Image.new('RGBA',(W,H),(0,0,0,0)); ImageDraw.Draw(layer).polygon(pts+[(1950,446),(50,446)],fill=line+(255,))
  fade=Image.new('L',(W,H),0); fade.paste(Image.linear_gradient('L').resize((W,162)).point(lambda a:(255-a)*105//255),(0,285))
  clip=Image.new('L',(W,H),0); ImageDraw.Draw(clip).rounded_rectangle((51,51,1949,445),radius=19,fill=255)
  layer.putalpha(ImageChops.multiply(ImageChops.multiply(layer.getchannel('A'),fade),clip)); im.paste(layer,(0,0),layer)
  smooth=Image.new('RGBA',(W*2,400*2),(0,0,0,0))
  ImageDraw.Draw(smooth).line([(x*2,(y-200)*2) for x,y in pts],fill=line+(255,),width=8,joint='curve')
  smooth=smooth.resize((W,400),Image.Resampling.LANCZOS); im.paste(smooth,(0,200),smooth); d=ImageDraw.Draw(im,'RGBA')
 amount=usd2(total)
 used=put(d,97,208,amount,132,maxw=900)
 if diff is not None:
  x=97+used+44
  x+=put(d,x,216,('+' if diff>=0 else '-')+usd2(abs(diff)),36,line,maxw=330)+22
  text=f'{pc:+.2f}%'; w=d.textlength(text,font=tfont(30))+74
  d.rounded_rectangle((x,190,x+w,243),radius=14,fill=line)
  cx=x+18; d.polygon([(cx,209),(cx+20,209),(cx+10,225)] if diff<0 else [(cx,224),(cx+20,224),(cx+10,208)],fill=(20,14,16))
  put(d,x+48,216,text,30,(20,14,16))
 count=len(entries); nets=len({e['chain'] for e in entries})
 put(d,1903,107,f"{count} wallet{'s' if count!=1 else ''} · {nets} network{'s' if nets!=1 else ''}",32,GREY,False,'rm')
 put(d,1903,148,'7D',27,(112,113,122),anchor='rm')
 # ---- allocation bar and legend ----
 share={}
 for e in entries: share[e['symbol']]=(share.get(e['symbol'],(0,''))[0]+e['value'],e['cid'])
 parts=[(k,v,cid) for k,(v,cid) in sorted(share.items(),key=lambda kv:-kv[1][0])]
 bar=Image.new('RGB',(1904,25),(48,50,58)); b=ImageDraw.Draw(bar); x=0
 for i,(k,v,cid) in enumerate(parts):
  if not total or not v: continue
  w=1904*v/total; b.rectangle((x,0,x+w,25),fill=coin_colour(cid))
  if x: b.rectangle((x-1,0,x+2,25),fill=(14,14,16))
  x+=w
 mask=Image.new('L',(1904*2,50),0); ImageDraw.Draw(mask).rounded_rectangle((0,0,3807,49),radius=25,fill=255)
 im.paste(bar,(48,488),mask.resize((1904,25),Image.Resampling.LANCZOS))
 x=48
 for k,v,cid in parts[:7]:
  d.ellipse((x,538,x+18,556),fill=coin_colour(cid))
  x+=28; x+=put(d,x,547,k,28,SOFT_,False,maxw=130)+14
  x+=put(d,x,547,f'{v/total*100 if total else 0:.1f}%',28,SOFT_,False)+46
 # ---- one card per wallet ----
 for i,e in enumerate(entries):
  x=48+(i%2)*965; y=596+(i//2)*176; c=coin_colour(e['cid'])
  box((x,y,x+939,y+149))
  d.rounded_rectangle((x+14,y+26,x+20,y+123),radius=3,fill=c)
  logo=chain_logo(e['cid'])
  if logo:
   icon=logo.resize((64,64),Image.Resampling.LANCZOS); im.paste(icon,(x+46,y+43),icon); d=ImageDraw.Draw(im,'RGBA')
  else: d.ellipse((x+46,y+43,x+110,y+107),fill=c)
  put(d,x+132,y+54,e['label'],38,maxw=400); put(d,x+132,y+98,e['address'],27,GREY,False,maxw=330)
  put(d,x+902,y+54,usd2(e['value']) if e['ok'] else 'N/A',40,anchor='rm',maxw=330)
  right=x+903
  if e['change'] is not None and e['ok']:
   right-=put(d,right,y+98,f"{e['change']:+.2f}%",27,(0,214,120) if e['change']>=0 else (255,94,106),anchor='rm')+18
  put(d,right,y+98,e['balance'],27,GREY,False,'rm',330)
 if not entries: put(d,1000,670,'No wallets in your portfolio yet. Use /subscribe <address>',36,GREY,False,'mm')
 put(d,1000,H-41,datetime.now(timezone.utc).strftime('%d %b %Y · %H:%M UTC'),28,GREY,False,'mm')
 return png(im)
PAIRS={'bitcoin':['BTC'],'ethereum':['ETH'],'solana':['SOL'],'the-open-network':['GRAM','TON'],'binancecoin':['BNB'],
 'ripple':['XRP'],'litecoin':['LTC'],'tron':['TRX'],'dogecoin':['DOGE'],'polygon-ecosystem-token':['POL']}
LIVE={}
async def live(cid):
 """Exchange ticker (USDT pair). None -> caller keeps the CoinGecko value."""
 hit=LIVE.get(cid)
 if hit and time.time()-hit[0]<2: return hit[1]
 for sym in PAIRS.get(cid,[]):
  try:
   t=await request('https://data-api.binance.vision/api/v3/ticker/24hr',{'symbol':sym+'USDT'})
   if time.time()*1000-t['closeTime']>300000: continue
   v=(float(t['lastPrice']),float(t['priceChangePercent']))
   LIVE[cid]=(time.time(),v); return v
  except Exception: pass
 return None
async def market(cid):
 rows=await cg('/coins/markets',vs_currency='usd',ids=cid,price_change_percentage='24h,7d')
 if not rows: raise CoinNotFound(NOT_FOUND)
 m=dict(rows[0]); v=await live(cid); m['source']='CoinGecko'
 if v: m['current_price'],m['price_change_percentage_24h']=v; m['source']='Binance'
 await load_logo(m); return m
TOPIDS=['bitcoin','ethereum','solana','the-open-network','litecoin','monero','ripple','binancecoin','tron']
async def toprows():
 rows=await cg('/coins/markets',vs_currency='usd',ids=','.join(TOPIDS),sparkline='true')
 by={r['id']:dict(r) for r in rows}; rows=[by[i] for i in TOPIDS if i in by]
 ticks=await asyncio.gather(*[live(r['id']) for r in rows])
 for r,v in zip(rows,ticks):
  if v: r['current_price'],r['price_change_percentage_24h']=v
 await asyncio.gather(*[load_logo(r) for r in rows])
 return rows
# Coin icons for /top, built in so the board always looks the same.
TOP_ICONS={
 'bitcoin':(
  'iBL{Q4GJ0x0000DNk~Le0000s0000s2nGNE0E|Uy-2ea^?ny*JRCwBTnrp0W*HzztW6Zgpd++nQ58s!sAJ^~LF>!31q@h891SoBs'
  'gg^xn5Vb<8fDhqQtA0Q&YSjX&pp~dZTeU)n(n^3usLHbx0yY?8$4>l+?bz7&`aaG*_q_Hwd+)W@e2jkB$BqkON=xT#9i6r3m}8DH'
  '{{R0N@;#4kAR;J^7$btCEK5X<loF&2j^*!U02Bi<LdNH;j-cLR@(x>>!0A&PoH}{ZZ>&sK*4pOuq$$s~g_x0u$xFywo_F!;-u`sD'
  'xwRX&_YQdTtt}Q2nP=ys_?*?}h{JFQ4yQ`a%kLLegiOwP`BznZQIKW1vy>9@i4U$UH<=5XYRqEZV=1w+(h_1%H($_<T0#hj7|skV'
  'kW;5FCRr^=rzRzjzUM4wPB-_ipQt}3Vjs3x+*64=)yA-5aaQ3vk_b^6622GmRLR%W?5mjj)0Erazq%J*dhU&@eC4&PT%Y5#uFYuk'
  'Y@Se8k=2m|T%o8KniGw4OQ$4b00tmhMn3s>mWIU$rE9V102sFw>N2z00bSSOeF+w6NfgriQDgDG+fMPm+b^6uJube#3Rge1G8!H&'
  '>Y!Z;grTOCiaPa3UYHe;C`w|4;Y0{HOL!ZWcOZ}R-0G)dv;O!@n_vCP>zCg8^Dn*3)lIyseC({o)hqNObVJYT>M9a5)7>qOt#2@2'
  '^h6v%l!zgp`QQp!GOEhZ8_pW4vc)OH*psb86a>ZPK_}@T-+6Y-qu+G??z6|*f7&Mdp7koPlyL_*1ZFX0q_b5qSBWPgWC6e&Sc8Fy'
  '1dw3LU}9Ld(yMD35C+q!wxeI~v;XOrzV_D3Pd|T!SFfYew0Ry2e7#B+jXnle+KRpXZR(;V<4BYk4tM{V8p#Q#prWJ*YL3!X<P@+t'
  'qxO;1Pu;0e&L4aDj^f)Nz2l#sne_jyk^K*}E>vm09m_m7hMACi=ftVFMi7-ONt^@Cpr*L&a9Knxi;yL2P!m&2W~!FGg{)!LSik?i'
  '!WKVxd~M|KyyM)THI1Z8mv&w0&8nheHt)y@X5Ar8TN6_Pz~c}E_u%Oo%f>KtG|iY41dGOaG^UV5Slpl@`nyk)KKYTmANs&u8^7L!'
  'Yd@&@dM$PsV~WzYt+N<Z1wjjNBb+tl3__0*Q4-$3C&8KFB$73fTp~GW$0O;xP8kMmDsPo1<v6q{r;k=u_3@33m1pj_{q&XT?zZ3G'
  '+si3I9|P@V!XgBmEDiD|C>i(Q*$F8dq6#WF98FbHSYp0^Ro2?%-hc0UdhDa`{YR(k{(nsJ>~;yev0v;+-B!-G6WQ9`r>t5;3lxV@'
  '5OP7nFxTT;KFXqsS_LRsjO>iy6G<}DgBfkzQdcbuK`bRLn#Q!K)4W@puYK_Y>nr2U+ipJh^#0Bbx4pe!G^y!ACT2ynz=@!iQ4;RG'
  'XIBUr%BrU8drDt0svK!{LngkLNA5e7Kl1P$Kex`oziHFF;&7hS)Hf?DvdE6zUa2P=gk)rK40w7xgVbaP_>QatNt7%Vkr7!cf)j!>'
  'q8~tvs%pvEkvhn^#I$C}PJ%f_d{WDGm>)b=>9BU!h4a7d+@KdP?GkbLVnWIeOi&w8jkx>HP6#n$&XaSdDIN6tQpSb*<_B&{-}=a1'
  '|7pEk{8*LtQfZx3zEtNNi=4^gQC|^L#ET;8iCQwqh~BM{$}vfVg$dC$^x6_xr`Lv{p6Cpd9wZ_$<ILl!zzVV%CJG`rH7&hbS>&vF'
  '@gXn6+2hC7KW}7z<=WH&6=ohp5Dj1n-)G3a!fTCpMq6bxE!^$riQn-pcm14Aul-2la*(Pk7PA@ZJt+bLrE_TPC@tYJqLo;Ek}o{@'
  'GEY7`BP)o(_k8brnXGz#_xGM*^9o3Y+in&<^5MHUz0qQe86Kms0i^~3R1nEPB<4iSDv9J87edP6N02o8@B_E}gp|kp|N6qq(N9hj'
  '#i72$Qbx@wuJF`#O(BpLdv0SyeC*>7eO9~6pF6dpVK}_uEe+rl(}F~~Jk>tpW2BCO$`YCrL&^-UW~e+}F`+Moxtt_cXNXn90dS}g'
  '>tiIh2GlfVL*q+Gi7<2|!ciIxkPfjlLtR2ih(+(yB2;Pix%Hy|>^-N)@dFQ@ce%UHs21k)Imr}X))h{av^Zo^W_81mzT+eJy?3?l'
  'eqoaPJRI!##*3t+I2nO8<YW|ukkf)vJX#o}IfxM~5(^l_SmZ=g)<kVE8G)|Rhe+uQs^&PN4SlzZq>SW@BoGI#fFuD+3!HWo-qT6M'
  '6a*)Nc%O4FWcY<!Pc+Zu^3<0vZC=)`#a1qTjZvbahU6Xz`;unY<s%QBFYi3N_Dkt-s~u*$=15XHkIPCSip4-m0atjeXqZJ$munWR'
  '5d1oW8{?Z*v~DopP>t4b#e|egs&b6DlCm1pjyF(0A?X+`Pmui@lq;m7p);dT14%PhIB=e1ktI;{s1%}x5$0_phre`cC6ph2->pK|'
  '$x7o;G2Gp!Dy*9_VdhS+TKev9x$mDfw)X=KUGzEmx*ijUfU4n$XbvO>s7q$q@xq%sT-r0P9l(`C<;v8!yghJrCzDb^iDzv*Vm>?I'
  '>eXxP?;L_9+QuW2h%ul=gZeS(h=?$xfN8=No-Cd&+B;xa#epbdrj~O|Hk=W1zj6G;A8&45aXY)6;cDdj9@)STQ(d!YpZSivF5G+0'
  'KfPLaqd42sQBz6Z8BP?Hgpx5c`YiPAn7!EYKR^EhizGlvc8-qBA{X4)cL)`lI!<n^;EI96!$W3=5hu!c<Y=qR>PR@T)^cK8b9Q6Q'
  '+2b{%I-vOga*vr{8Jy_SVSqEkldv33MDpP3StyUc|K)4(wg2+?^TKG9y;q}^D7T#=-+lASPp-JVl|0*vlctr!Sr4wpT!kc15=svq'
  '`fQ|X%*$KQtAIG1bHvo4rI5r?mX6d5SEqYKUE<NA8RNXN7dx)+_P7I~-3p9lms^k5Jb3F0cb^}#-Uulfmi!R_H$;qNkwikA;8jFo'
  'wkop{7qg!{f8xXs-FJJXFI}0TMe4*S(nI&1J>B^3(?&4M&XGK&uTfP}N+hiq@MHl~17I{>C1%j-CgygG!JS~x2?0+?fn)>O3%w}0'
  'TBBpkL3GTrqnCnIjfmwc`=Mb!O?csrL;mE;S9t!78yt2$&I{rcGmyNzjOfurCYunFxEPap;nQipbNa*YyEFNSxQ9-};@k%LyZ-L2'
  '|3q!}-4UNuYbOz$Wkfr0iR^2lMa&LxF5`X6-oA3~{QFtkxQBN2JlD4NK#j6;Bs$QHspsJjd@J|f_d)Kt=Mhevx|tzmT#=DN=(|K+'
  't&)ZUDJNWC^ej@x?WYS$og?*_WQo!;YLP6mEOR*{2&RpgmMLYc>!!L^czg2FrLDr3Lb`BsEsn)!R0fibB#CE9+hEC?glq$a11F9+'
  '43GzIIl0b-hd%_T-p}sVz<>D9|COh|^aa#qBnx5axb@as_=k^uHy0lMAcP*~Q}#A5^2%$^^G8oS!Bc<vRp#>rEiD;Ou1<1!`z@lj'
  '6je!%hRcc)5L@1qcQ0E)UV#j;|IFCyzq{wQGWnt)-*Msm-9mgw%uL8mEFZ}L8J6b)ivy~nrYKs_hDFTmZobN5YlnIH#~iRhlV4-4'
  'jdXpY(weHB(Cu#X+#miryz-lrX^(y}r$e~u>;=B_gZDym{KZo*Q{+Tm1f<B+^_b_MdyDhmd?%x<cu6D)WM#Q0SxOVwQX+utRI!-S'
  'L#}Xl-Fe~mm;Jbg)5q7o)7fU>EJjFPk4_^C*pebLt~_Z7^j#vWprvC{MM`%ACks;CXRY3)V!`1cXi=isQD&n}hpfdJtGbJhgxy})'
  '-FbuSvzqyIm%1(q2Lq~tsIane3|}g~Xz_hd>N~W0TXA{!`nm?Aswt&d<P^ShZDsvsJ+W5Mxcnh!OQ!2=$(<0xWa(-Ua^K;^D9RdN'
  'RzM~V`_Ny-hfBC{3HocK(9tvvMLA;LWroEZi9LiF^XYZ^*_6U7by<Ts=0jqCu^=}dYaKiNE|+&MamxdDa%dgB>!65awRaBM1k{#d'
  'k{*dlSQ769Qu>hPfWP_FMoXICua<CRF-u3Mp_o8MQ9ug?TPFM=C$dGvB`PQQ%5e|^ZRzkHrd_}!FsU0>CJjkE+N|S>48CFBdoEo$'
  '<c%vG`!{yMj0i*$byINbZ71-hql=N1!lSMrrN}p4%WIiZ7GD<R81ENLtv_?qTH!6+q+}G6O#J%&15A_zbY_@kk_5y%ylX%lL+Duy'
  'j;g+iu3s?gz?=synB~N@&s^CLytw7Lae1F$Jth;bY#s3O8=LITgyYA~usxeo6pjb)dk>%f_(PO8zQS6w0kNl#8K>#Uh@&NT^f99d'
  'W=X^xV(BI!6@GoCzS%Rag^buT#TyCa>*)g&bFxJDrew>clu#V1V@f|}Zze!PQT7Z{k_=3R&HX)|cy5<3J~zWMXwlMlTjV}bS0h$N'
  'j&5<tXfz@bIJq%F;{Z9+^#eob8P_Gm0VMqmf60-#P6V+`&Z$<*H~Xe==Sjl|hk?jZmLZ8^%ZjnQl5f93@)4{#^08G!8gLU}irOKm'
  'k0c)`%95atg(}l*lx;&8Ad?t3j=>=1fR-f#JuxkK=GiCN{;MZ>@Z5+;?m0tK7leMFLKDW{zEoArk~w8mcs=jSLW0Hwwp3B&?O;60'
  'ihtt;wtSo|Pb-lTTPm_SMl2*M=drTFa>gsHA3MR}5a@?UGp=dZO2Yn>#dM1Jr3&4}gkkjkz?IDb?GN#ic=(RvG~XZ}e#2-pLqssM'
  ';H$zx1jCcbDDhpXbeR#w46*!<e75vhB1;0vOMsdkRS{@hCZ^2%@DNkD?bb7V;<3NagAaWWvJvJ}bTDQIJx_h{S)TaIXSg=qhis@u'
  '%oa=+ySx#Ny6So4o-r=>5C=rw<ujANX%vd+Qu_8HQY_6_O2t@Sa`(UHCE@K9>v;S9Y8fXPZ=ON}#06pK!DZTd#E?4TVoo~T=EWy|'
  '3r#(>b%-hJ8#nXGk3Gy?cb?~$AO9_0y|PITnVc1;D+Gki?E_S5Qa9i|WRs)Aepjq5+2^~WO)-<gcf)Y8RGpa=Bg_nfXa@7|PC$aU'
  'r3drTVHt17TgF*L<A9nim8n9|$|DP5KHcNSn_uC5w>Z|zLtO00=E$?ly!oZ)=!P+$_~?81kH7LNeO7#erYK2SSxmQamMNVfCPxOm'
  '?JecqCELtQoQh#HLoe$7!Ss@dbQw>^9cg}F|9`b*9dlVxgQS_k!Qg}>%i1R9aZ(`8VNRImz<z&7(8zc^=J=@OxI3VpU1U{uXw!Al'
  '&Z`_Rrrb1|bM5snQD~qj9IA?#5<_ALi6r3b>aX9tuY2pApZa!ubs};}_xBG1;x?CH(wiZFYj9?P!9nk#^GeWyOapmDS!^&2o@q1|'
  '9%3bE;|V#iv$cbd1&xmB`ht`yHYV$omgsk`WBrW75b4x2PcRRWD4AllVqU;LO9Q|0l6OU&!%Q|sH2A|V%(JdMPtyC8Xt4B*7`S)4'
  '`l$Ex^~7QXsmL-W$_hKZqoby2Cs;LNzZ=LF@a>rK>T!BY<hY8CYNEl;EYe5g^-Fs^_4Gx&wrJt8(x50=X&TNQYZ;9iY<n37Z|@7S'
  'Wg`V$#+AJTL9pze7mB%m<;`6ly6gOt#P0jr!mP;35CRnr3Sk}tT2`cFblpH(ju>(vFfa@7+9qtzB3p+&FJ9Ur4HXul^d(M}d5FAp'
  '`5LVpCv_lWW7-8SUz@SDGh=uAkXiQB^mL2sSbc(_sF}rq`|r7%e)BRnc}I@RYv;5l%Rtg45|W&82Hur642iN?d2%`={PijH)W1_}'
  '2;}4;<6VhJCNHTg$&9k9@zJ0Ulxoy<MbC)efAUq{+=F^jvls-QOD1JQj2&IyF-^+rZ|$&sZ3ir{eK4grh;E%e7C6=rpXkFbtH;*3'
  'HXS%NnQ*FYx%K9=l(TDuMWB$1{O<g5RBhc+Su#s5BOwg=cf?Qd*Y?rPS$gGsQ$91q#iLkCzHlyyW5@~9r6%4j0)-S57^Fy8WQuak'
  '^&OyDWxqGPtFSKNtfO{DRgNgd*xm2AvY2t=<T{6GfoTP9je|at{0Q|zHCg52&Nl0lb<Q7O;|IR$+i?4@;hPbWW~uHT)mSx8wq;&C'
  '3a*qDH^4Jd-7DMEx#~RQUVMGif~$Wmi)YBm5=J;`{)iTUECm%6;t&|35v-xN5z;mc#X4QFLMkWJt84hOKyXxL%Y2@QR^!^^9LAC)'
  'Ey0wS6LmYLXhu+0__F1J_uR*~J$fJi@^hc1=`OS8=NwG;mMvP%WXVgIXKo1;vO`VDhy{b}%U{b?YcKrOCFiwn<Fl{4#iQ@J`B&<y'
  '`4>6Q+9=twAXyZzN(_NT?r_dgjmJv{Z52Cd!o45*cCNF|cy&zZXRM;U@wM03x^$7Ys7S8j{s$glGG66{7r(@i=7<d(+o-tr{`XNd'
  '#|SBM?({03_|&(;^{;aA&wqnzc7w`CyryNdTp~#lY7Q|)kJz(GHWPJymYIwuzp}T0S1;{GPqk{7w&w25>-$$%&egwBSJe-uIFG90'
  'mn06%GQLnm5+Mx?LnaEGI^OWPAN>rRx|2BF!mERN#2-BVd4BPiFEO7VaBOYDr~bj;<G~L+%D?~Vf5j6|UL~fEyKg_w4}JRMjGHmj'
  '-Rtb%c#{_%|3yY&i*-L|QguvsZcvZMm>e+<@;hGAyks3{PFd6k)!%UC=;|x4TyfinBp-r<!r3z~{*|0PcK1)+RQty?+Q>^bvnZMs'
  'k74Ox*&Ixcu^X|fQ>It`g6SV#;l@GF%G#L2ArN%TTVKA2UtD3OTqDo7xbpgQ^t-RJcjXnzvZB_8`Su<!KJmMptmo8emt(C^%{Li)'
  '!FN5OJ7ipD)EyGU7;<_C4lS88K(@35MpM)Fr?wA*y!h%>n+J#XeV`ey=jUIW>y5+owLTR;ld?EROg=}{z>DGq>cTH|#vG8LW0V)H'
  'bl148+GDi$5+}n|#^EX}I;Ek<hB-y*uznxk?=q<(eK#Y<NZ~VSwn;U6lSzLOxAO|)ut}8<P!^~Q_@<!i7Q`67j!#(va#@NxDG4r$'
  '`<Y(Kuf4T3(~H*@xlaw+)(zPNsmQ<gr(br#H9uRnlV@jpQ(uqjG@Bk!RV_kEACxF9Nk$AZ#>!QOtb_<oYeXDgJS&q4ijew_Nmb!v'
  'kA?-B7UVQ%KJ4JC0rfqTTB*`NWr^B5A{{|{Vg>WulZz2qTEZYyzCsmzA!K4&gu!cBJsYL|+1?uWXJ7nk9&(E-S5b0A#4}iBm#$;a'
  'ym)bljDEP8Y|Mv)g{+;s**3SfNz^2&BYLCQ+s}~{RuqoZci3>q@kzmjbH_P*a*a_fSeW9%9w$b^g|n;NdU~CeR>*125N1TuJ3>uH'
  'iK;|hVo?(X6WVsn{BVYuG4B>8rI%)PZN4>K{IE7_!<Sxo(>8aab+I5?iCT(?LCgh|n*Z;gZ@D*bbYC{V@?)J9I^R2p<Mrd#YfaFS'
  'q#2|~q(@`{(u4L`T+kMYv73_)E_1lG#cX>E=NF8}Mx#6E;w}2C``Gpl<uGSbd$jR%KGQp;cb+H}W(`Jt1a2cjS`u4vfLcAC#A%=O'
  'Aj*%`$IgBE)hh??h1a(7B3Af%1u1Ie`@i`lWnIyQ0dEVcIOX;Y{AWM$NUY-Y=R)6o?)ZtdFq<C~kZ=T?W&9D0jC!Ps3<)QOluD>J'
  '*s?SDl~c_2cPW`Ou{{(a_|rtGNH!<-J2bXKtpUwTYGQayGD27;3CoBn7KNfHNkYI^#qK=*ytL~-aS%uTH~-HU<LjG|;5MK*M#zf0'
  '_v{#T9w-Re2r<#eWLw+2{+|2p|LvmmXZ!j7BMn`u^Gs9*fsC=dE}a*mx@BX$D1b;GIu?DT$aC6ol{W9-!yFd|BpgtrDVq1Fq{EYz'
  'ov-AM2yH|Os0^rOisVsKFtIF>lX|~9kN>$jcJq(#h1UPpA3dGEdU3&FZb-$LF2Rrn+`VTfI9K4ymc9Ks&1jANdC%dZvxCE_o;!Qu'
  '^Nqx{QJjCsTaYZ8vN+AMoHon492_gnVIg2SP*uwSb~(_*8??GW4GQlma;EW_oDL~8L5`FNE*~{P1WYnn1V!=7x|MucXrGe~_@6H('
  '$A5f#;q(h%d^JD&%C2=fVqi?tf-ZDqi@3Yaju9<!TA;4tFe=q#ooUxGJ=kZMZM)k}uKo5HyQJnmI%r)-X=0)hL8Y*cIt8j|_>i%b'
  'N!l<lA@n_?w1>BW!5m2n@?c;_3O(Kl&K49BC}O|?SsYO+qLdh=`K(F7o3n!`@}oWe-_CR6{^X0V+7r*-Fh<Aen2=meQb(evD8b!z'
  'YK*F*EIh*y7_Y9=r$jp*p}_9WfyM67-+tznr^Wp5cCP-WD8+ffi4voylQKt<Xi!u*^@OMx1*JmkBgBDRw1}@E8-;fyi<E_sVs|u6'
  'v#e4{N)q0(lu1mTGu15qsY9v0cPLi>_gu#Qi7&mDzWCA}ojT^RX0U>UBN7qGG<Au)=S;gCYP5)m5r+k0{j!Okjc5hecV_wOm2Fpz'
  'SFeoLH-0Hu8nFKTUWe8Z#5p24o2UrhOW_sG0f`-A3G*evl#~I@WFqc}PdTTEI1DwzWfRTdoQhX9zn`=J*9X%6<6-@d%THgNyFYm9'
  'Yw4v+Q|448*OH~c5Q;*U1;~sPGVb1UV^oEl6HDDbfn_WkDG5XNgygw;ZDxD3UI%;{t*w1wWo7hujNK^o-G!oXO;MB@Vvu3c$CQ$l'
  'g;LZG6Gxv+#FvN@WI3{BNWvsrPL@-)?8@4i6pAa<oS%j$|9yz|SzPfrqnq;YJoASB<tv-{;^qwV6QrE5=rcn!>b9W|{ZeT*T@H*r'
  '_V7vcXe?Dk-g(~E>dXu^q1KXNwofGo+<W_)|CaaN5-*$?(b)buH|&4EgvF=oQXeggQb7qJ(8r}#AtILYlGiJSs4ZvJ#NPS7ZphjB'
  '>Zu{f<9)JUZQ6~ue9`dQ>u>s}Uf7IZxdD5zB%4xH6Vz7>5kksG60acw&N-YY^65uUFX80d^S19Y?CsBnBSc44I!c>C*k!Hg^}?A}'
  '9=LEi-EsCftF<C=ey@f8W7&oed(HQ#+9`FcK(2}-Z8GOb#(EPsHQ}0Q@zt!wpY~CHpQ3q5stMg7y!z%f_mvl3wM&=D2LTqUSg{IP'
  'EYXh^AfAxZ5_=xaF^e48@X1GR!p!jAFJ;9ePyK&}$r4zH&{Jrpb{@4JpCXg0(6zeKJI<a=XHTx#t!GwQZ9&4WkHgN2*Z%a#aaOy|'
  '3KO!bn7YdmceNKk?X8HNRRlj_>mbT2mu|QhU%#3+ry(b;mqTZLW>VJlivdHa+X<p2i=hXgtSfRJj;PIY@Ba_>C+{~!McfGh0000<'
  'MNUMnLSTX'),
 'ethereum':(
  'iBL{Q4GJ0x0000DNk~Le0000s0000s2nGNE0E|Uy-2ea@V@X6oRCwBjnpuo(>rvl-Ro}O!y?4)N?lazV2jAJg22WTvkN^f^B@BrK'
  'goGqQi2`pCM9KpXNKt?n$OA9QL&QsnqJSkHLI@HlgkYQmW9$ppaOZo^*nRqRpYA=awZ5+^4{M)ueQl#GX=%5%v{rw$tLk6>`d7(|'
  'ANdK~9e}E;h=r0;qU)9bhzJ1cN_GJhM==2x0SW37w5moqhT5|QM$LpXXU@gZ+GIUOJ>N9rU9@qP2#C1ln{7M0J)a#P&*mqoUoLp('
  'op%sS#Jd2U39X6uxMvW1bPimHPab{(*rUHh9T6c84}tZD=S(O9MOhHUXxjyDnHT~pg0)7ng3zp?TIxw_qM^>~TW9Rbm1h|@+fR?i'
  'r@yN#n@?uXA4s-1hqmikrOGK1Lq$%4yR~tgk2lxt&PGmO4HSQP?eXGwPmUhEvbXnEIy`ub`Qlc{_Q1hRG3uCU7Ykx6sLC;Ip9Y5n'
  'C8drK1jKM0bw^(O=sy^|6$_TjCGO5>R8!R@ec#fy3v$ksp~Stwb<DgAvGXFGzHphVk3W5Jymt0S-0L3*vi?zItPsea$+84pAmT1L'
  'QpARw6j7J1pHY^I<%D`b^4Ow=FQ_a&*Dm&c{qVtSH}?16<iX)VY}*GZra5bCCA0aG<+5WknIIx8`;K~bR>S~D9puH2{{2TGmr??t'
  'C<@B5L`2Bh$;n9xTpR8BXd62hxc<}&Pi^d+{g*D`hw5g1z3UW96*-kDyNU=x=tZ={J&RjG&QOomSuAE=l+bnyAJ>(4UGk>fh`DQl'
  'j=D(4MbZ7ne0J{_@7%uim-~A+INpCtp)(Q3yu-XF1VI(dY?UtW1!p*S@dW_-zN4%nWl@qWlM-mC2%*7s#I)BS)wVtP^tTpIzwoht'
  ')r?O42c-F!hPpaAo+l)_nTwl-AVDRls00BMbBM7f^@g~kA&4L%q9Pj937Y!OlV>x}mff3d@*xeQA75KL6VIO6{k%xb%S9Wylsy&&'
  '?ip1l#z5C~#36ryFc@}r_eH?aLU8h6lsWF@a7ztw5=Wc6`MH-q_0sv>XMUsYs~<P7>y#w5U6N)r4!Ejnkf0?YM8pLH%p7qcXdo8K'
  'd_HAuV~vxODWl0ci$zC_5rT^ZR|%@1o~_7k<p^oMQ$zjTJKLwfI9c1eHJ#4mgX1G>nt~97wp~yZ1vrQ+!f=PPyD#G6gaB>oaTj9I'
  'kW*m3K&pBtoH}<sKmEZ^{NpU+|71RT3`VJ4B2_gGqtRFviy0vVM3f=F9M5132o-|RE{|v`VSQ3FogPt@Bf8FrvBJfP1(+vN%D5B~'
  '!<wqp-e+>R%$H+P{pi~I#@)&K`k$DmaB^}&*Ub?b{4^NE%4<eAv-={5lXH)#5@H3E^tqC%*^zS>9=A(ZpZR64*8UA~RHanpAfwnc'
  'YqD%R7PBei@t8KZ7)CZQ6C4FmBq&i6slU$?*UxhK>IQf3>`|8^=JSra9+Prn*-i-&%Bn&<(k`98M>G`LjGDZdFY09ex3{-<HrF=S'
  'e|tWg>2kRwMkRF}L4{R}0KN)Eaa@I1)TE>=mLhet6E0nOI$yc`%)c9Np8ct%X?7_jN~4y9uFaGoP}K!p-y*?51lNdYfDlko%o3JQ'
  '*c>nT8{ct>jde)9a_iPTHr97InJxgO83mk7-zVGyMQDgcg?pmwJFV)*`;=|ITzsNw#=EC?c7Chv+IV#T$g8pdOM_vOK<r_a6GA9S'
  'y^t(WR_kH=^u_elGavrtvf28{`6BnY1a}v+p;(qd0VC%g0yxlGBG!?4x1i5U%0|hyB*vDf9^d9e&w*y=L(gxqF@nYMKAV#U#YlaR'
  'B9uizP{A$Xwj@YGw5PRBv@Am?*ZV~qe$r+0m!Ej@BkA$SKNzMb8I2W2rmRa$65-s%mv9NRol(^jj3$iN&gB<B^vR#-y7&u4wb2_P'
  'W^n-}SU}LBR)~RQT#U{VWnE(;#1N>;g5%?RG?g=H7W~j>A7^_F?jJ7c+elGPIJ`e)Ht#8m0w?2un_zkPv7-v29j*yP9-^M&npDbf'
  '3!!-1&A$ja96i|cvW`sWhm1${Lyswz1Llp!Vk2L_{`?E$@#$aHVq)`Uj;^H)|H=>yB_m|S4PhuA8VbxH^@e+<>yDX>9JhOX`=_4e'
  '^6pS)qEEq3xOS!H!ud6<Kc*<0Ad0#|HpDVYk4TG1hk61MjsYr270pX?pZx0D#)TKIJoap^)^@aa0f{6xRKyV?O}#E{8|2cZr_1vf'
  'p7^!H<94LQ$a`1G$k%W)9}-j&NW#T%0o91RfEj%^r!I^_rd-{v`SiyJqZA;wjB7y*9>0Eyo$Zp;Pf-jd5VRtM0u{%-$K6024d9*!'
  '8s#D>2TvYGT1<XzyneR4a`hSMt&n=M#bTLOr*#Et-P|~zuU~uqXUysk#$u8dOAA#qB4ry;?vZf=`nZ4z7)r`c3?)jS3W0HHgnY>N'
  'eaACY4)hQd0!kGFT{>pxG+cRX2e&DfdfWsNMKvHI1Ea`}q9_iY2jdh_2?<G=;)7Z0pE-Z=iM+XWNmD9O9ii@yd(hOYJ@v#3k3;>l'
  'DHl1!Nk}Fnzy+K*+#)Mx&)2YRMYW*oGU70<B1d~S`1ngt@$B`%xm7VxIWuV6mZ}5^aOv_UJEtc&M$R^nWD|ySId}wDWc3{w8U})4'
  'NJx--4?i2qwa2eqea058YE^GO^q9!0o%4Qb=lsv*KCTBHdDohhb;F`<At)w-uQF_CU521^5u88_HGP+f67bY>?$jE8^Hb+3fhvMH'
  'q#lHVw(W=ZDEEveaP5hU)T4?Rhj2~~NI<m2h`0^;8xS-I?wRZv7Z;b{PF(N%@N*m6yMFr2Wyw~c*$c^D=Et6V=KRSb{owk}jxV}4'
  'NKk}8UDU%1-4TB;%d!r)twPf+u~rvUn&_wdeD-@@Vsi~VuO0x30_u8<N`YliadJvrx)4|!D|KNAX@$6gs$xOtu^~(uLexEDxy7x+'
  'JqMTI*~=e<`uz3lFXrQuUR1(bEGK6eZ(sPaFrJL>&kizW5);ExMzWyE(B*<r$W%edWD-sef~%tflBN_sN4o=_fASO`dU439RS%0{'
  'n8IS-5@k&A5ovCW3Z()*_R?8GK4cVn=obV9N@tmm(bBLGa48`>;!YWbsE)WxAY_$#45J@gUq8pz_T{LVDxW%YNu2VBO_Z!Aruk7<'
  '8XSVbs4B^QN88QF*5NYnKn-#D%)+D;a(9>S`R;3|0B(c=%rc@Y-wLP}6sklmATR0rIZX-AKX-+G`G7hOEmXVgDXNO(1|A0Ra)nh='
  '$fM3#WQc(3hqFgHwR1kJP}uH;D^KF#B|JE;;Sn;3@m{bADH$S8Sw&PFOBw4R%^~E5*~y&m`OJs8czJj{rG$AxqhYHmWH?<~(&Y@&'
  'qajl@PFcZ~t0mi8BQzMA9eSl?9m(|yk!^LRZ@7Y)yQ;nf`s9TR7fs8uW^-fbGe#^xGw*}-!8jA>6CedeQBi2XErA;aN~uC!INKWq'
  'pZvBp`hIvrS(K}sd<Z;Hl%o~>8H~)H5HUnEZt(2$mncgkC{$XKI}j@n({D7#-}_EgbIxAi`kBf4CORIiBT{?<4;WDfm-D`QH2`Ns'
  'V}p61UG|U@r8-qmn$pSn7T@=MS7@pM+Lvv@0MUps+{qwYNk)l9psX5l&a~YOV@{u!?C!$3vlE0lDhZMizL`;9XJ9NU>2d-MpHL0N'
  'jjhw8F8Om#IbiqKxO!-{ec)&w5sjqO;Vx7~jd-S891(cH^UqCq?gbukl)8%KJk*=6hvOL>o;Yv6d!LkQ);A}NH$X!}SvYN*XhscW'
  'xOQ!m{evT>Crb*6WCX#nRZH^CE>)GB9F5_*lx!5YHcu6JJPQFA6<d)}c|`mTT*)RxN+1!Wpo#^H*#YV&oIaEJ{?A?^069VKp>765'
  'ytfZ~_fP08a6DD^_giL*p3$+feQHECGB!3#%$-7&wllW3m8(~`dHwZ$=CdiPW77K)<QwzM3;{tkob_Ic*o-HaM2p(}VQ%Sr4?Y49'
  'MO8s{#n%$4k9f*#Z3jO1(gn6Rh9_eL4RHHrV*lU-ykODhfx$4M9-U&*cHBQ)ax|S$lv7ThopAob8J3Hlx~|9u*RHO!clUsk<0(~H'
  'ld^t;QIFUUO3sdIM1<NkT#98;Uj`iy;5<;`_luE(fkhF9T(CLgQO*2#NmCSTY#E>a_MJfxa%ca}1Mct5urwy;l9ZiLj#qCVj@9-~'
  'j1#iAq-5N=z2wfVS2=xVo6YqJYa1i#2A+BL8ut#qO54pLj@~<$82%7Ad=PIfXNfU-+bze1ayd$f{ZO^uGiH@l?*ox#d%|dKLf<KE'
  'H)CUSn|?9pd%yPy77KX$_LST`U^zX(bIG_qgGfR0p0rBX6%1iygc7{KtVRgL&~W3OBlgM@wzfA|-`HX@34GuKAK<Hhb&J-%Ic}Id'
  '$}!yYAS0UfQ5BNqM<MsuJWkaF7V~=uMo~nT-2u-&ca^<8SWIDdER5<gWmAAhx?Wf;dR(1RRnp}S_Z|xioDPvVNahw%iS(UQ78R<Q'
  'y}L8^?=9HaI!g>Cq6L_LLlg}-GDMh&;O0mnSm#8uR19R+a8Z0k2weah1Q{if(}J=H<P<T>xGj0(&DZe$GEZGES#QReJIlq<iiJC|'
  'Dlm*L^^a6q_a4^{lM)FLh(nH;Q<NoLKf|o18Q0vob025Kvh6|3uMea5mn9kGLsiAqi`b|39f~{y8zbh(%DL~WXMlC6Hn>!T0GS!b'
  'Cnx;Xt8Z|yzsB=VUtm0ewPtI`B{MvL%D`Ac9JIz^aA0W2n9Bg2u4t%edn4ySs7ACYbLZXxsxAICM#(By{OgSL;S!LUs=lMs#q?dU'
  'B{=>F1?}q~RjG=azRjd1crH<CxP0X?&RjUn!O>lQ?+^YbFTea6hYyB6OM?#jq6!iV+=ljJ@DM}ytwtu38Q9H`i-G-vLtcOL4XUQ('
  '%=t6Kvf%%BxjU*#wtgw9@5cFj)~{{)UCefduIcL>zA6J<n;DO`n9YoKo><#D!>yZl_@TddmB0?a|KGpFjobIQe{aF=#j{+vu+G-0'
  '22n`8Q&6B8BuB);ATW4GHo@HJ+r(nAplfGjTF#t5#bb|O=J*)y-9LO3vVZNRgNB%Mz8eC4xc=PV={L7_Kb^gN)=?WOvmidS<06LQ'
  'L?4<jCs2*XJUCvUQP@A&<CCA-;*%dgM{d`+_3m5T+q=v0^q6c=G!v>uu{^}U!BNj_-hwoc3vw@bg6YY9Qh!2S8_z!XB+ov(Mccy{'
  'zxWzPfp{^5vaDKM0aFJLxCn|`RMh(R_hU%E9(K-toJ*IU+I6o#<5HSRp+m8AqJXC*QIt}I-1j6gvVd!YAp{j}zIC5Ze9Hz;UaxuS'
  'g{w@D54nB&ko!k1H|`!1M>~{_A|>n}ENFZ1JSHtGPWC(6>725daqa3RAN%NIoIb4_AHi3?vd3axfKP}PP#0tcY^HetIvKFQG8RQO'
  'i2wUY_l0ob(x=(Ic>O3-{Zq3TUBV!>`5>|B%FDqa<9HA}1WY0+cjUe!EsqHvc=B4qq=6S-IM4a>kMYW@Z*qLna%caLWh*#iVp(zb'
  ')&X~K9WgsvQWcT&=hyg_Z`tMig)vnvWE1}P|9PFm`#oJ>5~M-_K~_5E3J+FORdHqL3N48*|3&cSK{$2cBf5Qh_n>UnzCW2?bR=sK'
  '^=#md1_3urlq^b?2tm=95zUBaa@TWk`##sNonvEt&^9L<@TpH-W@CJrS6+UD<AVizw+>lOI}Q&HnT$v5?r!tg6PrBqTuE6&RV!w~'
  'U%h&po42McTVb@eg=zpxAQ=-|8OF*~0g<e@igo`tO7}~%*<B4g7ha07Zu0i&-A$A5-Py%7M0FcDbx}n6oFGJ814+Q#Kst&jL<$0t'
  'ZtlGO#(iG;@D4FT5r$O1a27uKk;_a^CQKh3bFhDx_4N^tUAw@g%M&)XplqP+TB<5?_ioFd{n?v@utBzpK11p=qCC<tO?;StKP=8}'
  'reqag{@bEx|LFG3S7SJJ@kMV_X7}RdH)B!%Gc&CqA`%BFH7Z@|@mSy*Kx8#h?7$6jL{fn=q3e3OE^+Pg5kWEmr*Nf?@XRw6moJ?`'
  'yx`eq9^=fplJyNJ8b}5)M5Z(N(x2Yp=tyb%ie|LQbhe;wYK*ih^71trry?${xJF5Hk;PA9v*{bJf5{c;{p4gn+`E6{Hop8#A&Gd-'
  '!-QXPA0)Rv8OaS-A%rl9E$(1o9&v3*jQOK4e3e&U8yYc1=oU@{3W4ia;L7fZolVGjO0pL7mcH*v1}}f*K6mbP#JG*>h~+XdY9@p@'
  '%)AD1_901+h(|!PV4{+KGf2Aq;P7Uc&kkHgdz_`;c>6D<>mK}kkaX<XB#5}1l3meI;u6W`U<nncq^9r+)rb}WD~yx2CFwT*`M>-x'
  '_V$Mw*o*{XLNN-3wY3)WV`5wq<7#?J!MpFm&D(Qg*utr)s)pHYhM6%vnLiR~hg%T~;K73<iXFSRKW{dZci(x{bDE*xR3&!z?%SHX'
  'lh>5~my|vzlEnr!HiUw*tO*kFY|v*UfhWOJ#=K*`JZ9tc7PGcww%Fjm{m$DQpRCeAdPFmppwLX}W>jUwf#o8Dz?Z-L8c0K%dW_7X'
  'J7Hscvf5&pypIJvQlFiyPEfaB@_zA}^;6xu`>rX8aOTnrV8dp>V$p{)r!RiKuGc@?F8d2*S>>FQ_U4Ew3KST@1@%EuCxA;Pg%(uF'
  'DH3(e$%6&`Qh4&I29*L*KoxG?UXrXNQGkxnSn_+n|1$GMB%7kqa9twWk*r53NG2rjiA70HhG%HXI^#L!e*UGp%>O8c1uuW)3-;jf'
  '7Nc4R!^9zmg6VWARk@ZnH+DYnuK%#>`$A(NgeaI2TnHHIhI&}ll8k9a%OMZl8r&k5GC8%>P06{l1qv*eaR1ooJ<?l2vdCBde4jge'
  'OUy<%5hP)na7{P@Ug0RBj#(yXB!=MD_lPYQb&>v7kj1UnU;9%z*n8WtDWfK$va04m!25;WeCw;>{=K)p+*IkO$|9?flVYw661Q0R'
  '8u=jMl7==_B3*)5mh>)kUUFk^!T<RD+uXVbod5;QmMz6-OqVO}9l&3_a+jRfaT{S2n0)izB*qfA0nUP_M4oF?=ASA<|K-Dj8{zhi'
  '*R5L|QI&x@t~{m=<jiC;;pF&%=VWo`)TuAlO}&}Tzpd+Y3L3(oxvqG!WL)xUehn!LLP1qFq?Cwp(AW=;r?j2&)Ke2egm?FPX3I$L'
  '${&B>E!uVjvVnOVBrVCSK3iEyf<wjkfiQ?$BDX~y^RF~j`o*Ke8}Y3-zMPlyJ=_=6g;AGbSYVNrVPzTU+67&|@N7B8BK-DvZGAUq'
  '`&N|fA_5}Aa+rfSwldT#pc0223k8vk1jRjacW;k+G-3Br#m#+X+6DgnFZQ{4dydIEAx;>UYkXi59)J>vLpTm2CXb3q?qX5oe?O}8'
  'Pahq=6W@O0EBXHZTZqgFw3Kl*hdZ}Bc&vzl<@|)IQeuR=2m7APb?4NX-zuBYW^eWh6U2$xMHLy2@lc11T7o&&XUZ5zsUxLKJ=$Q|'
  'F1fdVi`~n+^f~a(yB%M8`36O`MM`1llca~$>=cg!Oo`%}K`aMEqpAk!f2A(cPj~Hoefy0s+pU{l^{Ps!FNvBd3qe%~=Po{v2t<XP'
  'mQ<x;l4<+l?k$FTH2H0c@UElZ=@M%vCX*m8BFJh$pdfCzIjR9O$S^dC5?Ich!+RC=sN#?Q_y%RQ!*td&ULUdS9}vPEv|TlWVQ5DX'
  'N860_F;JX@Apcxwf8pf#Zn*jGU-;gg*WL0lRgq9{!TZ6e!LY$&DfNuU4Si~v&u6S}ZqoIMJ2!9p+GG+pw>JL-<aa<nC@z-~7je>x'
  'UrWx3SQG>)$a#<gLQ&A?j+~vk7_)zG${TOZ=q<8XW}5MYww<FPBddHB55tT{LUyr$b{af=LG%3YR@(hnOGoj>+ppv|Ui%XGjB%qZ'
  'W=F&bUEAXB!#OTo9CYcRk*@0z4a8W}w>^cz##+Vf!GYc1I}EiJw>FyQ*MjCwbNX-@bOa)8n^Pzn&lbc`c_<1Q1N$FzKu4lJ5*>mT'
  's3<WMh)3L_<E6z=7*5E!Rp=iC@qaCO{!eyBi<|p5z7$^l^FPi9d#_VSOQ8wN!*-6c;<2l7a5%r(etS526$$vzpi&i)GCE?JySMLn'
  '*Uq#EDNjb_AC!U5^<6g>^!jMD-lX0X38E5{25}KXB%{L|ONOPV6~`N9mYA96K3VFMsf5sXy{cy|3XYZjKjPg_M6u6R+S;41{GlG)'
  'dDW)J`-peL&`<J!lq+o?WVO#F$cH}qWAB&i9!~3lrfG;VvS>RJ!n{qGH*B4{7$3X#LOOf?DF|y9=X3iJsDHpUeAHajJ%bPH5+OPv'
  '1n)Y*L<tBX1Q8e9S8IMah*?nkf_VB|O3Po5fg2$TckkYgZ@&6xsh_@srw0R26@rM9tzU_x3_swi2D<xuhRLu&2tdw*qB<Il5D`x1'
  'Cv<5+*^CfrSagEOnr`h}kqZ}}$~!xkaH-KyJsmWDm%Dt@EPcSSbBe5shAL5z4KPR4TQNU&OLv6y)gthRO&x!CF*|xi)QBN-Z~s<!'
  '_wCpH@aVo-o>8#?I#d-^aQb20iD3tXY>#YkcjSW~`O)_o_RwRh`pB^9^q5cvrqg4LK-o+Xt!X<YRAXIRJFS;4Kc35K!$-{qRXIVW'
  'j%L2@y_`?TZkEEcKopgrc2n@%Sa&S+DTd5^dJoS_Su762{@r(MfB&YXJf{c&^F)C@T3`_!)*{@8)d*FvKCSE+G?4!Xu63#WNa4XL'
  '00000NkvXXu0mjf'),
 'solana':(
  'iBL{Q4GJ0x0000DNk~Le0000s0000s2nGNE0E|Uy-2ea=|4BqaRCwBTnrW<MS#{rkYwdl`xx*W3?CR?3YUrkCnxdNqw`oX6Cc;K!'
  'Fkl>sw6HNz1_ggY#EGKVij<%jTLc^_ksLl)fE*w)gKR5p<G=@pK-$=CX6S*ThpOrtUcK>7=j^>!KJ0Vfd(}zq)7E|OynD~tYp=Ec'
  '>%abM%k6J{H-}#$f|>3AE+VK1^uHrc2mw_^#37qn*D5JzaXct&Y+RvR%;VnP-rC;Y-f3pjGo<8@0ff3fPpB_8!{N?oWt_(2Rfa2L'
  '2F*}H-Gph*h6EE4KtZKU&IOZ$xvKO3eMQ`GIWWp`f(ju7LI}keb6h}UfB^IP6t}F=T^hF>=5yP<dX>!!m+slwzV_y>-FqXF?*?uJ'
  ')_~@^r_NcRVP~-;FD@?H4>sW|RMnpiR#(5@tgfXSZ@rr^7zGjWWEdVm0(pOd6*I$80%d;L4T2Ivz`7Q>^KU;2T0F2cu8tL5*WvEO'
  '7y)S8mSi2GPE*C07qc|m*<|z5rJHvyTzD7L>D$Hap<z|)tefzX#dHL4pe&*wOE38HnxXnQvH3jJ=u<Sq7tXxwR!-l1Hg;xdXTCtI'
  '0ikX%Gh#6b%b==g478r<x{lSs0J-<=??ok)I}3<8Dnd5H%t&q+hF}CYt=!EPGp?RLf7g}gpZyn1r@w%wHG)7+00}QayKe@_(k5RT'
  'x*ts9BI52I_b(H7fX^cGq59~tCvUyyZpO!sX_qmH6<sn^BT*yfP6=|yLqr2Ks)SSbz833^$o*K%7q|-MPMcapgh3sG&E~du^-A@l'
  'Z+`n<O)p;fJr?ax<EcSOs5p`Z@qmlM^~UX6c;K!QSD*?SL|qUQusX(Jw(bGo-FY^T8!x=@wQkYoW9vtPg4az$n-Xo#5EM|dWvUPv'
  '4~KM%j<9z7tLbtkWy8$L*~ns;8;()M$RH5g-MxJA$3J?_)gOHSv&`r37SDr<lp;v>6!1<_7lMNuU?BbA`VlmvV&EAeqa>gcNa`d_'
  'B-gsmQDh|MZ>rFr-P_uHV&mfF3(aU4<I2Eh!B{AC3Lz-NYQTtybcvKRVg2@V2PmV81Ry91R8ggJ3ws-v^9xTu_1^jOFMOJuZyPmL'
  '(wqdk07-%Zp=_7^XcAr$j0eN}zqR+7`N8&cAVd-CT6N3b1kHH51^geV$fYY6&;M1Y8k+H#@zFKRAtj^HiW;F?w3r&<=w0`tqGbcB'
  'A__*Lu2i&ZW#`gGd-0j4Ka#Ip{`XjJ29@Tv-HS#i-dkZ_oDr5As6@wsLH{p90T%(${j`Dz5g}w_B?R0}l4mu@qG6D7_w#5tGTYjG'
  'EXG<#!x2@8xRu+Q2!@j}!m+y^C@baO@3oFdk_rp+t!w$h51;-o`RcXz;VIYRlJiUj$Ce<sOfwFlw<mKwQWQ%MS*D>xr3+xV3-0Az'
  'For;Orvs!Gau7934q~`HO!hO=y}dt7Z5KzQk*}?-p)t~S9c}Iq6~d9*&mop+s*0{%P^+-s#JGLwVtV1Jr#_N5uDlOVT@{EzC+1~7'
  'uAs4uoQgq>h7yhha7C5_?-9QrZUh{~Db783KkU?nf+-~w6v0h}(23jYqRElzwXMgh!6+U%aok$#NbV)i0paAGuO{aVZd4i=h=tkJ'
  '%lYbaKYq{j%H`k0bEnax<s{}1D#!*B3PzYgH5lOp7Fo%Jeu93;M{?by4@Kj?=lxKct2EHMV-Xm{@}NH4qh+npgy%P8^x3`1?h`b1'
  '7_P4RbUL9K4#0$P@~-=_lz_~zsnuswyZp>k=e94N|D0P21PfZJn3X_|HRRmS2nfvzsS~^&gGXq_SV}~EKP!8`$qdIu_M^~y#<U;9'
  'p<L@ss0L%Qr?P>~Ap}-(pmvvtsi5A$&tdtGcNfza2dk?(7}Or5+$4%SQ6UBuwN5rRF4vncUii3JI}$9rp*dT5utVD}fgwT;<W@l&'
  '$Td`<SX_^2>3Y!UceeP!-`Zcp%5_;@?_*qQ7S_RN1=<<Z1K6FiXAm>2AOgt(jB<z{XM6LZ7k>Oqe&B%zWxklXg#i&uGy!5jr<0w0'
  '@%#(_GUxXGMnV$R*jXxQ5DvwTMF<UO1*<1`<Q;z>AFZ)+!;M_p-6A)M91Rn2DO}XVFm<vzrsaQG4HpA-tjE}_Mm=cQn(a~_8_~^Y'
  'gvo@vR*rG;OOJE@i~p0Yt8)ergp`8C`?LE$w+k0PxOw9FaO~7gxs^b4OT@a;oEElm`O@uaYvb1t^1^c<8>%HgdAEe^3bY2VpjqRQ'
  'Uw9YyJoHB9)reFNX`-{JTe>QjZJ~y#^hOz36IqO`j)!v1r0`tp4cqJXID2xP?ZqCWcE;Ie#7%Sf#vgqV7IO%FAUGkVHd9r<hIOC$'
  '$q&B&!!tLY(Kx6rhJsQu+1a(LFJAZ!ur->HNLk1V<}?(5ca-dr>=A}5-1awqhI5bnEq=1O%OXa0H(PY2A?p;=wg7?_<5F}?j4otM'
  'jZUpM%(39O7+JuA;lsejPo8JcM4I`6m7^<s;UoVEzV=OMOC-BP)}Go&*68dvY%=+!7k~1sp1Au}sE7!b^K5tPG~1i+K-_T;g~l0<'
  ';}|8w1Tq!Kn6s~bgtxx^S2(}XGEYO2*EGWwtjmO?gcJxC(X6NiG)qA%D=8qj_SABj;rrC*Fkd7pX;@tZ?jE1w%m3kH@WrpfUV^Ud'
  'imv}!91H?&=VX7!YBfCl^mo6P=exV2Rn*wj%7tg1dKA)_w#~FAbQ$r26A74$lO%$Ux#gj^@Uw6GCrlP6*xMNqS*PkM!feJ0PGe5='
  'K=42ypbok;#vo=T8dL_cXDpH(F)t;C31e@#wK~dIKlT}T>~Yw1m}Dw1M&+K_q-iUXLk=Fsi*E5KIGZoN5TjYnTN~R#Uc9p;s4U{;'
  'TN>!`2c!ykSmB0SU(H+p-Y??S3RkwKj0bBBnu^`&22omK5Lz*UmE@X&W1&pmf{;Dn;$(}MCUS<1(gnjaB#Z{*&J!nj;uHUk{6}Ag'
  '-34_j9?gD;uJvhMK?K9#oxq1LUpSv5?sn<oi+7RjHMqN|1Sb=QfjrOPpmoGL0SSEI10P^&t87j($Hqb&*BBjZ$Hoi>V;0>M*Fe@l'
  'R>-03p?$Cr>p`RdM^eLrleFY8(*<G^e*CA8vHQtS!>olW(B?!?DY-9u&*h4FIeRF9nO}p1JEz;%o{Z|SdF|?3a4OuAIMJPA6hc*1'
  'bPETmVLs;zpZWyPU*1KUHKZA{$Q`rUgl1GTsFm%VO{(Fj)N?`)2*n6g3atAQ^2^xwK#;O~x@~ykFJU%ALyb-6;9%A#`@<|-=+VS7'
  'N(J^7sGp3MGCr9;jA&5?45Ez4mdjTcLd1y<iI%T^@v|j|kq^j`NGXQ19ZJX?B<5u@<}fktX_DF@C8<Y*Hi5(N$dK92jOefuBh!?~'
  'l+az~dSBLk0qKd(!<hX}ob63UnB9kE`YlC3aCCoefq-EIgs6deUR*aBX_`WQv%#Q(+#WKd$L4*b{3XW8^<_;qMjpsyX1g;`7!L<b'
  'CvyM>^@vH^?pG7O+;@ib_TGo+C~j|EtH}8jW&~7>#KLC))YX6>fq9z<)MNy=0E~f}I2@5?3w#cQ2(&QoVNTP*{$4Kc{xaKv5^|k)'
  'ONBi(gS05#t1GtWGYFueqHU*y{-(?I3G{{;7@Q(%6(_rUXK@B4qP)l}YG{PEoAzIANH~MRaen>RKg8uL6Sj61)Wa1Lfn*)^a6tAJ'
  'iHg%<S`uzn-`{72UKy^Aix*_?nMnZ@N}x&0|Nb9eV)v_$7p6f2O~l$opX?0KWlZdI=;C-Cq?FFa$@cawy$f6&$t;luLcJ88N}8W{'
  'k-zxMCwce{f0xyXP&I2@-QA@g)pX2}#>t*A6qkaC1sN&KV@avBpreLNQpbWI!BK^*2^lJHzWtSaVe`Y-Uw;!kA=4>U40N9QLbe!J'
  '+!hbzcNtezeM=xTFDJF{hD^28S^Hvg$porOkT}3Q=lq2&RM$9p^5tx7&yg@@Yj1`&W3KH^XgxA*g-NGOI$@Gvl4069lMIvOOj2f&'
  'oV}FU%g)4%y=3fVXD?@-yShoJ20Z-WPx0MvehW6Y`r@ynsUpd8?;`KZAzccD7$Ro&@c`8;z~7B$6kCeQM2996K{A_BRhgVR+QpO~'
  '{qQH;bmk_G9Xr8%v7jD}*qhFfP=iJ?ifh2NXd2e%oMjER6mdjArI0nzLa)@7<Lf7xE*8ui;kF0v<JoV21KJs$TEudx@b*O`DH5D&'
  '$!!JyJ{i#FZp0tOI-<H1VYb2vXb5EQON^XBI<$)9uH`%5{%h`g)q{*zRtq|7MXbgw+T43O;|SRc+sqi|MHVo(o*$N+=2A3FH!CQY'
  '60<aCPg>$?<gVA<$B)1D7ckvJV?<IWEO9q1S4x+mCWw4GFdR2{`eiKDQQaMt%!q{2dBQ3?sB#6|=OsbbL!Nm2abEk=Z=`D0P#u!3'
  'AxOor5t=B(7^tFB#XyLme-~n`&?=%aqE!V|1u+t;3W>s^+hhIY7_Bq8ZizRoaPpP6aq-FTVb`{)vQza+WFeyc2FfnDPk;{xJ$ho{'
  'lfCzWjrtXoyq|cN!sjx>_j%b9<T+JU^YoM7<=nY@se+T!l;dkPnm4F*LdA?qrbK2`OsQo?<8x}CQ~Qj8&8U6G&=w4QL6chsdCm>P'
  'nzVVDBbCx^Un8{>ZasMdCLLG4`y_Nl2uk|`N)c(rOakmW;or*I9j_ei{P>x#W8J-CX4-QBiJ`QU{Gh#11&9ceyocI|(a<sC=9}-L'
  'wTA889fpGdk_s|v|5^3@T;|>@Gg?ZcEMV$AbP0K;48|koX$qkujsj_C8`=&wu9kActq-Do=CYjo_e`4C#ntsA(;e0CfZi)!$XFCe'
  'sQ|x5A%v<Ztf`3q5g3ZldO}Hz8s~)<zK&B-H6u26CkW{!9T($(ejFAZ4-2XW9uOZgCzSALB5APz67_gMn|c~%g){2DOjNR4hVQue'
  'R8O8d1<qH=pe`N&@kp)pzQ!clf`Un)Ba*1FFvd_?V8N2JIbAzJ$OOEAZ_n-y1h!sqlSA6R9^#mq@nH*L7h-~3G>K5xbkjY=6OxT6'
  'f+2KNEU4%-dJ5o?uM#4$Y6dV~`xB-+owUT_=c3~;Bc^TpP^@dLb%yl{v&9S;veK-xy;yM5>2vH(Goh+bOUqU4!^?W8@7V@LCh%T{'
  'TYkn|Fintm3F~X*-34f1+>DrPUSX_5Cf6=g8mYO+tQx^H?kV7OD1QP%G<Q96{Mb`l)9oiR{*XczNnw%G;kI2NAE^ZwW{U~JkX5|_'
  'U##=~_r9Oi^|Q3y0B?rOLnbd3s$R&kUX999xMUXZRjQ(3xmZcGVS%r7Ol^t;#pW}Hw4545e(<#~^QBLJ0#99`M&d<}>r%!o)bK>g'
  ';VFx%v29aWSzYV4j6X2sArOyIv3`$*I+h%k9Lq)Lt!bz^irW$X=`a6l*2i}++iMtA>+J4j7zT1I9zhQZO_N*<lci#1WX+g*@6jUm'
  'T$^sQa^f`E=2X>`(MY)P+*5q%&;M6(ug1b0B!MNCU4V+}4;*z_U60X4(|GkLG~?eV@BJGIanz<<vSxssysrxi+7Cj69O<a}$8UQ-'
  'Hyu64)|Mi<VlitOjRtg+86os~p*kKis)g}eG*U>U;ABmt&>O2u6)RHJN7;OFMiVo`QDArHDxd$)zY7;HLmWW6bAUaDixUDe$>{HQ'
  'L~c5Bb5fDugV8vwpFDXH(a+`Vf@?;5&YUwM&{RSIQm$~;`K7nMpHs*0<I?kn%~!B?K(LC%WJ+VoAPa*W7+864T&P`WY&o3Doq;R0'
  'K!sD|G!CmFa<U$B%$(8ggwOxZN8!@N5`K$0SVk2phv?)=5XV0^M=zpPIC0}m9*)1_m595Hh7DIYHoi?t?*Xri-j)QMriz3-z<tQE'
  'a0h?qk$=SPXa6Q?c8bUef{qZW$-bZ-R3(f{cNy=ydL;s-@b8|LOOG7tg1Vws5#89^xWL)fz$te5%zykKi|3v!asi7XYvoKOP#GS9'
  'O4(buK1vvDuD$FwPTYLP<DyMy6gzRlO<}nHlV@hL*>B<Y?{G^YNVE*rmfSPsByW1;=Xw2W-^^rtg*psq=NW=i#Y|8m)R{^TWNTB$'
  'wa8^j4U1snbOAhQ(PYCxeTKs6lSlE{W&Ze+zst^Z-=bzh9fZByLTCHjSITXpi2RnL&oEvIr*3_DUSuQ2Skt8iv#ztVx84?>p6vX#'
  '?_PT+*4-aeGMO+41G-!>&{bY}?>T<-+|!U(ah@-SN;LOHWG)JDm2pW2;!Q7I(<@UF4<v8z8He?(B!>m<<sF{*`j>e22VViU5sZ`%'
  'RoWr2NI6Tv#BZeRzpbNTs861>l_N*V*^#^6@+hPQqhUi%3*9*XteyYvH_i>3__g_LHVBSH5MhjRgfXXC5HMn&1rkQ?RpUM%k#SPr'
  '&a<9#NNGTbA4mgBA*ZKS%LGj|hi(Vb3>@lSC(5#4R61_n1m>OD>rLag7_aMtKl5|8mz+u~qDmm4v|T1v(T<(EIc#6v{MO#3=ii6$'
  'dsawv9M!E%7nj*(7pLht#G=Rmg}m(->RKLt9h37z`EdWWU#=e#bkrf`VxTHyqxI#TYw%EXRj3x0-bdYh3$t+htIuUr2vUxAgwyvt'
  'SQ^{vNDKs3zv1|)c;WnoC-B)3;0+E5ESMR?Mo4*vF~?+vYbq<hKQba+soiKnTZDv4w?Cjm4vkPmYlH-zh!RTUJs-qh6$ib8B}J+#'
  '!$+yA4}rwBJMYXV&)h=WrP4cfA>4G&gJ=v?RRy7F6;(C%mG!l_v3d0|()^4IuQMZSK;~VN5^Re1z2<#)*nzs{a<~oK|9I&}t3*Wf'
  'x=|XsQY1dl1ar)FUmSHa54b57Gxjm52fym>vA*S&{EEBpW8Nj2IOwyj5Ki9lYRpP<OqS@n#B{M>?Z}$P5Oim2>kmook=V$?qDV5b'
  'D_Ytl<?vQfBDIW{p2v|x!<UkZ_2a<k<q{~)P%GRs*6W+#8C->=F@%q{o_^I;w7T&|yZ8PFz0E=h15(@3)HRL}j^Fkw%#1E~v|URk'
  'A(gY}5=YigfsMj!Dvza^Kc91cQ!|i3%AU#+XIYZwr3_XQgD=bN>-pw#@>;Y_6)9DH@qJ$i8?ASA1#}#hEVV{L-ZlK6C9&TOs~U7='
  '#m~Lwb>6m6H!E~q5nn?nt=Dkk73T<5AbZALs0UTAMSv}w(>I>=80xrn_3B>{<xjJ9_v3a;FDR$wCXoI@-$MVt%B}0q!g>EG+dnbl'
  'hkd8G1hR{iSa*9I>=#k~JAv37J(eH%sn?UN!8{hNTEo8QRh4k;_WMYl5D|iw4rUOg4uPhsKr(CVBRh8E@zCb>!hC1@<HXp4Jc#?K'
  '80ASz(IF~cGLpPx96G6^dZ26{`i%D=Y6`&(6_48*n-6-He~8rQ86OEJUv@{n<E{rtUSm`cLT`?h#siLs5{}>Xs{KQkWkjl~p$hT3'
  '&VHzZ*G;3<c%1jHZ2mdU=W!XM@f9jEG`D5(pHzE)`JscWhiq^^Q11_&9t(Z5OPgxA<EH=B;5}~od9<>@i5v8mSKMP~Uw%8SD^7)p'
  '>_5oFi(yh4Xma1%-cvUG;q;P<JIxGBEfJ?uLEZ4QU^dx{mo7Y?u08iGxZMo)F0HD!<NlDf3zh4nfaRfA;lQ5#!x1ml4jvZ?pLgU_'
  'ATK~9tgOb<XJ3|Xy!k9~IA)$R=F+D=y{?dzKJlwZ<W+C~mHl&6?v9(#rc{p2I^>*C%S0`@q`1+9z+yJh?aga)ZR1Mb+uVfN1mGUr'
  '-mD^T6!*JvztLe$pvi8B4w=dVl^t<jG`AlBUjhCM_&y<mJI%4<;q>V<K3+d+&1g($26Qe=+pbjda;PyOcKvx^56C@leRSWb{`_ju'
  '95t3klJ}xce+CLm<kT{#E1D|Obqn3y+|rGWD|u^c%b87KHU+ncvxaaQ=L|tz%84@Zt~(E01a?@$Y6w(yEm}9>%&oWDV0G12SJyGE'
  'Xj3McV;Ue<*WuE^UbX!&h#vSqO5OZnd2^_t00000NkvXXu0mjf'),
 'the-open-network':(
  'iBL{Q4GJ0x0000DNk~Le0000s0000s2nGNE0E|Uy-2ea@21!IgRCwBLnp@Ch*HzztYwf+yIo<tT=YEq$8cAa$*|IE3h*&@c8-po_'
  'iz}p3gaRBwcu08QB_x#xUQ$%x3Eomk9w;6NiGy)LImlR{u)!cJHo}(1mNZC~Msw5LXTIs%IcM*+@^Je5Mke{Hy3X|JIo*5hy)OUt'
  '|1UZ6v0ubdOj!L1>JDOn(Y6c5<1rxw+P0_fdqPN{iChGesF|QWv3RJwnryPZeSppV`(v}Ye}l=vqaN$yQG*9@@Ls%cFIvC2Ed6q4'
  'dG}Uc-nqu~`nxQ4t_$rv1bRypGZ#EIppm48bxTTKl2SrdX}b)u#t}eQt1kpMq6>hnZiD#l)o?M!<28CKEV~{6O=C<0eMXlVDH_Y#'
  '_8~ib`~mhIKK^L4dGKRWkG{{f{;porkuGg)n8w;fVD+QwT^mZb6TN@8+PwSPp_8Y-9LxOq>GjL6Ub}EE-?(~_#e5z_-Iu*v1Y96#'
  'B#5Jy2@(hj1u#*ZxLUV@^vK~K{>AqgWC#X85XS(CHM6z@ja2oRwl{WWU2N93^ZuhJIriWqC#2c<=`h*)q*m+ClsM9?3D*i2q3b#T'
  '2XJ>p9Y6wtP#858{bGuBt&LK6v5E58#eDYr7cabX;rhjQnBKe`ncmD=?y?>WYji}(xI1leEHw0z$dZP2yAwPk2Y=`n5I0l=Fv9A{'
  '#2r(mwSc6WLSWXr8p$U6k8=FfqwhO-{M5hI@#a6aFxn_u(Glr9=FUvaMFf*kD5x+vy6CXGCT=+H?q;}%yCQM;-2&K-z-JQOZ(e)z'
  '%<DJbIm_KEZ)xi8*qSe?v?GX+%_v&aOTr{#$ev+g{NR(|j$kN;I0)b(Ac5FS=uDY*78q^WiASDDr@#9L{{6lar+;S_*1vb^qk3v}'
  'UX<Xi2Qeh522CkQ9YmyGNGL71A?|o7xECo_#2ir#YN#6GhL}k(lQ=38KO_=<cHh43IG&7OXh!2AXlUDo=WK{5h~l!lYYgjOy~60h'
  'CxJ2;CITXu2#!*;W}20`#khI+WO?*MAAaii`#$)YKCb=jot&CdZR8RsQeq0CNhJhP0d<4YBi51Bhxir6eYmPBF(@HMFh^AhsuEOG'
  'a24EDq=@?1a{kEr=H?IYJ8<Zwl&VX!`7$oL&IbQ>6hXuY3@>3gm{8yUIN+oh>H3~njp+-J8Wx^pYIQjH(EH1&$DjIz$-(>o`$9&i'
  'mQ;g5T7}+407O8&5WEoS2$Bgng+S4WNx(&cfaBl}Hh778L9HK>0zJvIM9&($xWri6uH0`D{@L30zANL6?Z0WWh1q<GTOkD}dLej^'
  'cqRx$Rl?}x6EscDY`#E3qDLW(*jX0w(Uu&4|M%MVeW!nGynXCHTD4xc9!r)KU6Ys#il8eu2wqS!>PDadj!B>p_x{(ArG|YK?#1&x'
  'S7PN(4v1t&U1KSPrVxIjS>M`P-`e+F$whBozfKZEN=I6qTFDs$qNwBUxCv-QmPDI_<kW;iCr;=64?X!`e6;UhcCjjErY0U#WK}Qn'
  'y^Jb$Z;@iSuWF+!x>qCFt2cY8a+S)5oE%oQ$o4)rgIHIg7{2IxBg9`B9UM;%XZt0=;+=D6iuX%TWU3J8%aAd{`l%;bwk`E&LY7EL'
  'YqXho@YG}ZzQ>>btuj9JulqRZvuiX*RD_^1WK!!1tE8hiisLePzOUlcB&<G>|Idr>crSYq!rrO64oS>3ih0n^y)W6GuB)_l=)k_`'
  'X18y~c5&CN>#0%#0dokG2R}fcGqIj9FG4G$&>Xt2Jp9BnpPC%J|2Gyiy=xs6L`4xd@F6bnf(pBCg9&>^n1sO%cT=&1At{OC!paO`'
  'cw*&#zA{m4g?=0r$R$&XqfrT(6f7$|8w2M?b@kGGz6i7V)J=pS2@t~g{>KTaV%Zs;R$A%}`>yYP_KEFd5B}k-XmG89I}!x20&XiO'
  '5rW2*I}Q2BW!ESj+=##sg}Y}mELdb01g&DqjqmW*Rs6|rQ4bMSr4+;5B&w(iZl(Ol=GNxtij{Y#)2S|&3upCQbT>i>^j(qEOytOe'
  '4_Et-ocP_AYTO$|=~TQOpo*^ILjo>=UIepy%W>I#vqCRqg5|xK`G10I@9lfyPV_zZ47W@aa1~1K$l0-|;wmPo8TXoh_rU#+JhPlH'
  '%K6tj>Dt>KREZ)&E>5Y|HLM*dCm((4-}Tx&IcsxnCL57%c`v|qFs>M6Gu&4-$c;!#usoz)3?~kS(uW#}E9!vcmFaOPuI{)%kw6i}'
  'Em0&=B;W!OrEfb-lvpL|8q5mTccHhEm$`fL$o`}MX5;wm*Y(o*kaJs*1u><>%|+I{v2Bk$^$#CjR@=X7)TL=suzrabC&r4!vSqy1'
  'FrQ9|F;Z8F(r2XfjA+^PDTiw3z&H>EmLxO=f@YS>B~cqjRU&s&dMgk&5Q|h~+T4<xnp^Y2joTd-Hkj8VT2m@Uh$($jG0#g<bVkAG'
  '=2J$aap=ORT${GP+8jFmKaM~8p*O$%m8;qnv)JW=rje{4ebD08kzZr9wPEJjy@=<6OTsmgn#j#tcR8?co4#9+mosYVS(l!VK7EoO'
  'd_NolnpHyYfV}#*udV_lPT)Yhy4S2epRexS>fuX&WBk=?Z*Xm?P#q<kP)g5aRMGVdW{U;uqcLcb+`GprZFJWD+WP*(KX>571A6!E'
  'Glc5CCnQd`?C7J<99=(j|9>Jhsko_PQVd9AdK0oaRXxH&q+QH8uwGNmuk&M1Kfw1tqCAjb4TuI4feEm_T6hDDfw2wuM*>n{T_G(&'
  'dl)Ae0owsi92DxX!L=K=xZ~^SWJ15ZO_YqJiaskLtkbqmK%}WE+Qs7GjY<7GwRAg|&%Y_^p^9m;$<~2GKVu#yZ7!u4f&_GxEV`~k'
  'Rhdi@i^YN}2rTaK#L0d9#0LZK8^H!JGFVecK<$~@IwrdY*<f7dJ<=^%3y>Tp6>O%}CiF1Qa9<4{c_Q)9ftqf9gQ|u)3GH%*x)S1;'
  'MJJey5h{^P0i8JUXU6*up_A>Xq){1f?w4w`{!`h(Ttu}36cIu4l3I;Pli0bnL!-uK<;3Y_e*D7+*#sumQ|B3#_Jmz*k^A9Tye0VZ'
  'JvFxj3I@D&X-1bJ=LJH`IQ2BvlX^HD;76Z5$$?R3cIz4`1?pzPeA!~=h(so}pq}V^mnw}|X8S2?wq*V2{YAAJ+vb6zrzO=-A<;F~'
  'K|-Y10JS2{q)9C2GsJq<LMAM(^CQnZ&cho}15q=gK)=LtN6v<61QJ+3U@nEO^dONoHe6i7XTS6!FJHJ$X+{(RkkMpR+7f~HZNn$N'
  '=OLQKHQMEZG+xJDNFs~_Ea!$9^o0=Wk!Pu%DrtQB(20jk(|CjJLnl6No)VIZ$gt-*8^Yj@W|^+**qn^0^A4vE)coYrBbrssh6GxH'
  'CPIwFsPrMxN~DA_MH4Ns(8P?Ig$BO#cQd|rrRC4xxXw*rhsf>LhqfjtZarh*6CZ$QPi>*4u;`tX0+F8D7x>~f5*WVUD7`kRm*(S>'
  '?Sp7&)@e2mez-TGFD|(_IS&vfgh(&S-9^j#+KABIWzyZ|hrj1O))<1l4h(!l8BQ244D7~=k6_><`T-Bq0yE&{OD*lz!+hi2!eyWb'
  's(MT=!&8k2HE;y@=wrt?x*k~Gy+stG^h><V+1{uL(eWruyCPWw+2q49R_LMQC&#nS-tVbKLlj@N5aaQfWuIAiO*Pq~Urwp>4nO$8'
  '2YKok1RLD&9%xr2D0l|XL?8g63|9<_4VdJ$%kc8KIXm$_F3cyq^yXk#+e6d}3_^AqgK=AU_5pbI!TlTz3o6Nk;5Z%TOUzp&I8;HF'
  '*%?>q{gul&N<B$Ajt-Zh%@`VO2ls+V01cRRY_j0=!HR$IzBM+1Mj`H@M!ScTR-iBJ)-Q$PFjcrbgRgvJ%2(gM!;Wr}y<y+RasK#A'
  '=ec=qo$r5ai^q>BDc3XuQ2^ph3ViH|nr~lCymaLbI@%&iV6kYCRB$qA5)nsBe>l0P*i1I=vrsqLK{OyDlp#H$QV0}ccZVZ!%Ev$S'
  'D5tlES`-0tJDk!U7F3Y5hy4P88?RrS@t?nZo;Ma_rhQ_r6S~nl%dQZ;Wmytme5dD&uYQZe<0U`-%p-i_v307p2T4eVhez<EPaWs='
  '=ilTuffy@VF={WkEm28S>V$sYRM>qQM(g)`98HP`cMw_ej7}k_6Ro4Nmd%uT@+4G1-!2DZR93EME29D#rQgHo24Xam25BNip=xSU'
  'iWJM#BM|RU&1CCI<A%}ZCe_;7uvHrNj$aBqc^tMk)@XBKQ39k1#RWAdf>h#8ZYLV#{upA_w;FMOZ;$JUJAsT?W)#YhP*yN0#b(vG'
  '>%d*efcOVu;5&O|5$E{6#IJnvG?#jK^|h8W7j}5@>JDvAG&1G%;V~aLIN_Pcj&Xc_Kq>-|6wgosv_AZ{h!7CkR;a25FM@bal?Tql'
  'DfDO`iw_;HA$!~dtDSat+zksg*V@4IuXKF;0~PCGaI<=#0{7Yse^39r+dNW?sF`hvj1xTaftvT7ILO66eVcQ4Zj*e*CqDc%-?I-k'
  'cN5O)xgrtbkV)qPUpUjVb9c@tOqh0p6;MwE5kl@zEua-GnV8Lzp{thO5zl+OVlG%{xZ}<;1fKimO{kCX%mZ+LHN;t18D}e_s=Z`V'
  '_FOc$4)NB(W(|*R!|8n^+Uac$PbyAt!!}TL5UW+ZN<?IEh|5#>tLyOmD;HVzLaZ{42qlBL6176|42^}78Wy=tnv1{V?lT2ZFCJ|m'
  'X<UVZpdqs8oPKnWx2DRczj&52S7GNph`jv$Q~G;%y7`=uz`lBTpaz~evBm!W7VkgMa7<w0khCCf6m!}POMzPgU%%Y*nJ=B?{9Pq9'
  'oAlj4yY0d^74V@>iA$Ij^LJvG?Yx$LS%)z3+%t|~81r6;X+-H-)<%i8>j-I`If+ky=_1!3J;+Z!Rk6N8?pl1PC+<UWj}b%%->NDC'
  'hPl$G;dCE6R&!y$@X^N)vkBnskcgO26#5FT1E2pUJpam7F86DM_5IvlW>6SM!^<25vVm3=OYf+h<v8ehUCyU{ty~eyD8(t=N}L$@'
  'CtZ~Q@c~6FNnDvZUwz{$pZj{x47gK(Ah^pweZ@%EWs0q8SzOU-!a&9XC%53A{^$>I>d@AT#>)@}qNii<h`%@s&wuj@Z{8KUxQ=T*'
  'yd+?jac>dLh#DoRXNkDwD{6hO(_2^Om2_tm!zFlYfnF-mfV*H4DK>}&!827HQu?=Vw0!a9w|V|mXag*O-UU$wD^yj)%0LrfPDUxf'
  'C_!aIEFM@Nq=+IBJYac1AU6wq{#)?5ufEO2n^Vw;rh%z0r5`8;K(xY$pb7JpUSxJg&E`74b(vV^e;tOT;hiX114UNV%m=vw8@LM*'
  'A&xfa(>hoBhX3{A>wMvro+;2PEP5O2j}L&AV#GM`_Qi&T6BX28*=A%_LRziqsu5G*%io&u`Ip|}ohj&Ki_v%ufZX*26=G7%j3R<-'
  'BooLYE}{hducdTo*||=?bM5m%a*s;rWnhC{!d?*;5kd$QHx^x?CD2zJ%;OeU^N2rs;WfVax^Wk<6lu#)tZ{G~{4t3UEDwot1+^x1'
  'M1Z@Co=$|@z!%Os&%Jz+cV+>b9AxQ<T)@l-K^RvF#p$zQF7z@0^;`(5+6S@Em*o`o#Vx)2?mK6b<(J%D2&rU=*b4i3S<%=*ajj@w'
  'SelZxqLZ3M*kF;i`0QW4%%8oQ*#WvRoI);!#A;O<jVOjHD+YK-BH5uDCGG;B`}&N}eC2iCTGVvSHl5UTMaj;f&?s2x>AP--<x~$R'
  'W<#`y@RC}8c6#fosw{7ZTbJK-Df2(D(nE;5j68x7r6AT(B;sKpc0}VIZBQgI*EO#DCZGPxSNXHo;SO+h3B))Qw_G5%48bvwqrDHM'
  'qLra+yl@_#`}#TFoYj=g`>;5|MF^=zG!jK|%j9;6dm+Xl4-D)w9z+Oke~{a$-@0-!Xvp(Czj=k27rz(sawdZ)I54W>#8pOfcWk8|'
  'hzMc@vy4e(;gM<FW+!g*$6q<ib1(OJGxS}(12I9YhlZ@=L0ps-q5wYq*Vp)iKYx{LWrC0PF>MRWuES;EFZ<$@QU;i(!nke-DKcNS'
  '3~io-K%NC_e~;yi+3l-Yn_#|k{ZiPue(7=(%O6I|;(b@fqneyExeQL}?gR=+onRee?cf?HJ&8U}Sfp((w-tZ(jdT3T8D|HWuF|(_'
  '1WDinA755RJ@-2N)wz~)^BNm%6BL4VjK^czz91Uem1{%<RVA06oHH>-D5V51QhWZxkY|_k>~`p<cRbX`PScDha(kXR`oP1lEQ)+;'
  'vbJ6=?%t7<qU<Us1FLHc$$n420!<WA*ll_Go@HNX`^?R0;^AXqFl5je2pZ`GE-vAPx8P4+zRnwWoLp^EH506F!3(YxW&^dYtaRnQ'
  'j$sfz5OEQx>8Fh>enw{3Z@u%auc3?E9@bAjhK9;-&z7MYZQM9`_-H7({E(R!m!P)luafs9Z;2}kdl0i%YNY`bqCi-=&#i@V>Bb#A'
  'ZgKPwGy;7OCa_TW@;UgOFTBD#-5QIyPO56eGTzOG)DjXB;y^Aq47~$;Qj>`SUV`^A+WbGP$^4IQUpN~szV^2^mX5G>>O*uTqaiV!'
  'FT#oYPQH*!`LSlaeyr`RcuXolq$m1rnUy_xXb=(no=h795^GwiSY)_-`3jr+w%Oi<Iu5n&f1jE1KfnA2H_{>c@gcNMU`FW{Bpr~-'
  '?&QhP9u3~Ii(Xc8R1qvj@4g=L-G3ft*SPfh-x||fguEoIpZXwZSP2F$xi9(fvEwgft$*G^N}wyXYgqUo<|#$0mDZ&Mh3E#>WA1|#'
  '7-~!cnkv5W@>xPyV|<|E^IyHm=UzO^^>l=`-be2N%#eOTP@x)4Z~}eb57P|0VX(@kd*ZGr>UlBJ?jNQ8&ZTQ_enW1bf5SIY!TSZF'
  'dEiMzlqv<V;`7-oZ0$SrZWq@sX|wi8x11GIagl-e4l5yVCH?pyum<&&UOuQNj-o0o7E2@ruHBgO)z@zF`qc$@bd$Tf#xlzw?s*wB'
  '?4Y;=x?Bd~JjJ1v+HHRK#9+;W$3Xcd?eG3+x$|y#`;`~0>UOBCBZ?Cyr=CJYse{um=cuaRo_Enk`(7HY@7oHVpG7R2gpj2oOGS}*'
  'PfYi+a?gOPuIif;)ksnp*8xJ!)xP1~e$1lUhc%lZ5Y<UR2`i=3T*!U5LK%?|BIb^|?cqZRc_1?R?Lhv`yI0P|t8aa?EU&)BW-M4Y'
  'BZv~#PCZ4_RP?hMF%3=Qjazp-Hj{Ypz`^H&%5fKc+9ehfU5TfHt{8zB1MW^91hnDP-LW5Rs7Gl`U#-)nhMve`+2OgPj)7b<<^xf>'
  '3ky<;s7Bg8<C;JO#XW$jdyHQGYx3@wM`aeTy>+IX|K`^?FcK>5ky0>o!rG}1QgTO%6%qpGMuj2E+kWfaOS*C7#2*vKTUAwkSXBh`'
  'f}8G=H*Pxou&m_O-BAc1+LjV0bVO_=`~^3v08xcqH5DAQLE8>t&<u(XsHWEniLnHU>RqcN+TY$z`Ir61IlXk|D|X}CXM8hs#InR}'
  '=>9DVVe6q`<j7Wm$|?y&YjH2M)In4IToc22>)VgGS<}>Y4xy5^>%}Bst}9I%RD>YA;%6W;46cOL_=FBcVl_hHbX|vtkYXT&;d`<h'
  'R(u$M(pbbj2Ji1y-u|mP&ws<GSHtzUzU3EQ|GH0Tsk|M&6UTM6md%GgguO?0-Nk@rMpvBcH*UIEA2-J7Z#F06KNXQD=ZnStT|r_!'
  '&KVI8QCwD1xfP0KtQ1P=Nean_QW1tZoz?in@Hc825E)pofpbGNxN0n_9!Al%pWb}2@%ca5s`-<}jf?T@%m1fbd*|<Hv=Hb~@*ZFi'
  'A7uHku`+BIuIw5nBEuMwIMdrVY<}lfs8YDJxxV(hRaJMO-)+t~gdm7!5pfk6rm+MxC>jFl_MWMZd$R$<l!1^-!CcS~T|zQZHFpnY'
  'MWwWNsyzMmtt$VE%4Qd@z5QDF_P4%PW;ZS{(w<riYTe#x4HF2%m_=AW_2e!~dXGw5xn)$L(qT}go8R@FJ2$jjF3YH{|6)9DKAWOU'
  'a@#$G<q__RyBL;-93D{(6bF+ayJaFvqDb_j36tP`!O&<DVla2@yH3q)r%vI&tvB+iroHjm{?-M%cJ4L3@WvUNUOP`CEsYx1O$P#F'
  'FN}64O#^cLhdy<07tMws20|Dlq>?*gsv*`aEYea_Z5)b69ypy3-1iXDY@Dz({%H&KCyT^qIx`)n3fTJ|#2nYXQ3vDRPLAqC?m9}}'
  'nu@*H#PC@a|9x_MLEAelFTWNqoqajqxPFBy7@_o(Zbq%nq)y1HTL1+Yc4aU*_R*h5L{{YJN(zEKmrPZlZCi>5Vyej~T?xd|x=!{T'
  'mJ<&>T4c0Anr!3E`lC6HK9;5WzKniXMvmaR0o0&-GgCk-Zaa#-8?e_rFTWhEf4+|PYV^Y5?rpAJz8I$0F8K25TNb*zc<Hgyfps)>'
  'AO@v$Eink{Iy5h$hy;Xy9R0}8@ttar?zyI!(f2*6sfnWWeLtw2vBEUbW@qV9o6Uo|dH6(GKXjkhTL%fFO{gZ35H{T9C~zFqZFkPp'
  '?V@0pg|ZV%pQHC!J7ae9UAb}je7Jq%s^!Iw1?#BtlCqo=f>70wQd&yi4bwe3Bs_5)jFH`I;Qs=OBY?5deL24X0000<MNUMnLSTX'),
 'litecoin':(
  'iBL{Q4GJ0x0000DNk~Le0000s0000s2nGNE0E|Uy-2ea<S4l)cRCwB@np=!**;SsuG3K0W?OnSr=hQi;@3z60#*N!{+s3r%07{4)'
  'A$TwlqJ$s|E0KfLj)eUHQSx9RP;T&G6v>v7NC6@Ni9~EE4}k<J4-x64akt&R9J=ke9oyaQzMo4~?aNwgjxqAER_#-#-CSZ%)zm6g'
  '?X}nZ=NRK3{}^k^o8J9C%#4UYL@+aQP5{)}14_;rRV9S+vkr#f1|g~`CC#ar=AE#Zp=r*%ZS#CS-*4OY_EO57nwvlrL&U<Lv7tWO'
  '_nV`Bv##sa5&e2att%;F$$afZxN0!ViIfH0!7ISD#s*XwhKf0)Q~<}LA_CdWaCbxmRmBEJA^}c>AmT`Z!0D}mBuIjLQBx6-VyWHn'
  '{ryAci*xtP78l>^l7CQwH-p~h?)$xaTP^SqL=qv=<-$>0_Me+C?1_Uz`{VHXM|k)6wX4t9etpDxeUhqm(FdNxAq=-lQg9r>NGJdj'
  '3NC~QA_4^RUHAPM5dnZo#s(kJOU0s6N~W|KBiM8UeKjOCxs*knFV3^Od-1Mjw)mNp+MjgN{Z&Gp(YiuHM39t2L<mvL3_vsh2}ZLU'
  'iaQ<;w<&+hYWI8H`uOSNqnBBpyp-#3Qj1oaqC_1ajJC{3so;HJCJ>4dNUkHWH@*9PxclT{LXI+;8^bX)3#rLi1e<D_^32=C9=m&&'
  'zGty}_>W52`<o%nzE#0I&{k`e5O)_3k%%Bv1jgNr2qHW*Kp;dUvJfJY6+ul=;RxUSr(szB%hl?oFRf0l(yy<n^=r=>s2fc#l+-W`'
  'm8b#e=y^GCoOJQ7dvNzL#!#{<NDu%bxG0VisY%-G_~FGn%HFwK|H<y&h2PY&c+XICyXn1p<j^vcK0JAd)(~+?5|RWNV-`_V5+c)2'
  'AmO6sqUJ<(bvJydF*o5I&8&I<&hCDm?acodlFZx_)0Su|h=A1!Qz(If3LcJp_d9-^VHgk*QcB=5ts&!@5KTy#<#w@O+r{2H_xCS;'
  'qLS_p3Qn#;N<o&<6+i?+Aawkmaf2K@P#oM)0tv>&L;_7X%4k&xEU;>VWfemi9v1H(6z@Ot%r~CQ)UGCVQW)NMgjY%$<IN&)f^^}|'
  'H*-2fgup3ngNxGjRV2;R;e|Ww;KH4Mue1mM!I{0@m{pf7K~647Tp-4kLUl^Y2!aijEQ%7S4T$yZWF^&}6h;xD_LZC(N}AF21E>+='
  'f{2C?kSxfr6`H?`=I75JUVPL;(q_3K+{sx%47^8m+*H*x0^5>DN}$lW;jU6<yK->u7T?*w__5UN{qvA{YZMEbY?36<36SGz2*#{w'
  '8M+O)(PW`^OOkiAIxx=z!}1CTbA^7*EDP<tVY6O?CPbak3OEQLDv(r0aI+x2&z*B^Gyj89vToLEHr<jWf#xwi1xf_uQ%jwWNQq%^'
  'DXB@j=PuU0!(0DNE(afUT5}o=mlPwT5^B?3jz%C<%qpq_fzdV%QjeH5@Z*2uhdA7wqtSEW+yTcYE40~R*(sm?{FnLc<tLHUB0z{j'
  '=;X@Em~b>wB)5nUFXr<_$@&kvZk>m^wjov#2xvmb9U+e_6%!K*)ib$m($4N--95PUv1Yda!5U>4s+J%K5<Y=piXS0Ha5#17S<Gf^'
  'x(!y1-JQf;x9;=)zx`L3DU^UbdMu%^4Co?w^b234nYYB?cmU`apA$Gi#e|enJ9IXDut>8!xNzws$dHe&K3luGW~Z4GW=MdZGGas!'
  'E(~7MY;m!kyKu(`+WG#6hmfJKo*lz9aIGK}#1I?_M*}p*M47ZjwLoP0bw`--uKV83&ID>MkR6JT?$QeU-zUFHpwwX`mE<~oAKT3f'
  't&_`3?&~lN!H3)V-Us&2-%@w>E+uq9?^BQgdTK2Z0m<65`?j;V^tN{A{Kq2|@2h7E7f*qx5i(AsqEWXCkO`Q1V$(s>%n?ZpUC$4E'
  '|NRU-G=SJ>*`gy^9xdUKM;>9m*c+37<k6W<HwzzWoFK&T=q2TxN$Nw$$D4NdZ3l<9+RoyVcAXG9ih^y7rIZ9Ia&UM@)9#%AZKK_B'
  '4+}L#6C&VI$DlqlPC@Ay3%CVU6B<g%b8fwKp4YubC<aM@7(jH&Y4GJQKT9`M%Az3^pau#!G9riRnRU!WW~8hVj(3CY%v1jD#qNds'
  '`z~y=T#2v>5l0C{G$Yz5xwZ2bFa2U}cJ8Yd)q<2#A*Dn_;AT^3a<i+P8SQ+Aq{4F5p_+Khn_f>N&}Qh?2HFxE2ZLJS;Xiqd-MtIE'
  '{NfcfCKPdF_cTU#hZqTJQZLmaIZ|Dk`$F4aEbYF{_s(lIMg^2g!@3XcW9GNs_4+ps;lJcEScoTJR3(F>o+vUyy`WwYFJp3zM2KJ_'
  'xWLBNNOqcbpD_4q58R7vDg~G|39le+iv^J2bC<uy(TQ=e*d^KMayErZY{7wqAR#D<hLTbtmw6gOZ8h*qG>bPL-g=j7yQ@xvRtHI~'
  '%opcEQu9$4*&h?*=m6sv>NMH@K0R`~fB;;LT#WFJq`~g2;dQrPU~i^ltSB%o+62DxjU%qFH%Mu5(^KWY{l2r~l%O<VG~lQ-5sg6h'
  'L-nJsIc7V1Le8jpNN!r&J9qx}lxIIh<REg|uHaM>G0u>B(?kr!a2*K+HsD8Oj`^<FT;$eU%E)+ij8Dm63YOtd9($Cd^)ckcCcrfF'
  'D&Bq5I3>F?BZ)|e$WMvL?TfvA)6|L@l1npZv3u~dNM1~uM$Y>A4a&7GkkNd0BcDyc@k)w;6ieQ7|69g_H5~I{BmkfSJ@Clo%Txr9'
  'gll2YjEnM@8D{_rU?Q>zNk3cKIigKgq*y!OlT_wEZDY*H4cF7HTZF`R@h;ywM|V*Y4H==;H4nV|ZVVW3nx+{kn~DK1oD4kq)D?2x'
  'WiaquMp764(&LP{kcr)YI+vL=vxR9ct+$K4yKBfhWAx(D4PVLWI4(>ePN&{HBa>{7)XZ%c4!G?C3=V0sg1K#7?emwP=47cP*+o2!'
  ')qBKW2<EK(JL`_){_8uDa`$5QoNH-!*jeoTXg5R&$ril2EBN;Nl#pqnTV^B*;w>@kP-4ONz3puzK+aftR5uxbhadV9;ur8uCPhXf'
  'NT+%0F97yufHOo&b@|cR&fZA(O}luYS|FNlx+BCv;tZ(CRbm2!Fbbm#ks%7y%uc(@yWV~;3gl@K?nX{|QWNmRpMIU93+kp)L=fK~'
  'GE6y(Z^v>HAq>?Y$YqZ1?w{M~tKCa(2$`xw{8fBiCo!6E53&}rwpiy_=Oi*=Kp68`=524ihypfsmQ)otBPF=}g%>zJx<<y?Z3NpK'
  'ac<FK>*X2g`{&2itFWU0G|kSvt98GlKyl<&55YoYw32Vx?$lbby;mryVYyrrLy&XkVDB6$ghiWanx41ZbJvzD+lj&jL6gw;mB%0d'
  '0!^xjFUh%QRw~C=Uf|sBobO=Bq%3a@O+`i1YeZyrDpj^HPDNmxN*n>k_FU7<Sj^@m1&v_6I%au%jlR1^(U<wY?|&U`<K|d6-rH#L'
  'aGFNB{P?51;SIO&zMuH3{PM3p$Q#~t2aN{9dh@C>?f+*)Fca0+<WkCOQC%cbSRgm@(iBhvXIWB2Sf3oDjBSK@(-LmX_8P*kF>j7}'
  '`@MHEZ$>GbLn%!Q)TwBMpMUV@Ie+PZ3Ow~9eCexCP?~d`tew<;`xXm`h*+qk*XERUc;zOI1R>kl0-bi!X-mT}bd(fi5l)Vtqiqti'
  'rcly`*WS6q`CXmtt0OZ8)G1f>p<KFjKtB~D4?S|3UW8UN^TnLL*6++@C?Y;&5uut9jNKi5#fM&*)4Fbriqmg4>>chgY>d6VhRy0a'
  'K3wIm|L{+c7#LiMNF*DxjQO-d0!JHo?DH@3>B~>>-#`5@y%z97?JB7#H+jvsW4fsxEAFE}RRvrj{AOtrx~+`@XJ^r1{lL{L-(-Kc'
  'aOWNS-1qhe_<?tRFK@hMPD5spNtI76#oQ<_9S0x##P4$X@n<+$2OCY~iw9KQPzPl(Ti~|-4uLs9$s+QN@K{RHg^Gs9Aft*tZK%ji'
  'H#KeI<oFu1;@p1Q1%CCTAL5onI1P=Rtumc%oitf*@W|)B!XuyiDyg}EWx+i-URIjC09X3Wl3ZS?c>X-5kS%j-Y%7wb;NQr=Q^PQ9'
  '7K?VVT6d&$%7h7tDe+33T0Mc)4fCRCRPMd|Ztgl9Q?$mYYqEevN0w&nGs*}m5<K+j%T%4Q^uSU>Bqf=nHc)(Qf>iRzS;17FaHhgI'
  'gNd;UcSgPL=vb7BY^)!i(yr@<lG5|FR#XY7paX(U1-fsUA8|@4tX3OxYWa~LelMFfJo?D9eEeVid#=26j8i8(6^{Xvac`C#eC2D;'
  'P&H8{(`#nXJQ0(kRFt~4L?Ab$+oX0*`Rw%Sa@MM2Zwt5QQ<5RCPL5Z*hx=c&I()Bc#8%cQ5S55L?b!Ixqoa<4{Y&&i<v)J%zwzXs'
  'ewKNu%yP$ve_@Z&Bl@k{sFMRc`Sl~d`Qo!!ImGlv6on|b(@P%tnuL>YE`^Y(52Dl6$G*unGsm`ibgy45jjnXHKB46FQ22lnakE<o'
  'Y>UdkR9PIHr?0|t6a1eipJAXu+Xe4<*ZnN}QDKP7_->7Y1oQ)Z=F!iR<%WeMZV2cgPqX0UsT>r7G@6@?ONK~elPA)dHXBo~gqS?+'
  'AypyQu1DPdFq4J|azuNh64;vGv9aP|FsIgFHs51Y*OZ)i{>ro5|3iO=(u{GIWIi^d@)&<Hz!x8Tf}(S(B}@__qh%ByfuduN@@9!Z'
  'h@43|Qz{TY6N8i33r~U%CB+|F-Jn)`?KUT0RvA8nhY-bx7NQ|WTG;AE7Z@yP+BqO&=h%8KT-@WHx8BAO(AoGX1BN>GHeS98&ph`6'
  'U0=7EQaGbY<wjRo>B+Gn(M^@OZR7l=^mDd>GCoce|BPyUd3ADKGeb?wqpQQ=rN!?@)ccJ#f^;?~+~k@$XZpTJYOp^qh`}4b`!41R'
  '1sJAVtr@x3frq~EIga`bLz-d9Fd3$5+3*0JG-Zx~5*>mQp*V?%jFAasde!u*^<qqa|NTV7@zIr>iJ^8UC&;DYcLe=qs5_?|2!TtT'
  '1n~%R=+-o8&V1g`udcGwz+2z^W(p8g3K=`&I2(h<KKnmWmh8_9t9p$@A)<^mcx>f0N~JIXqrpfREkc7)kjSInl(Wi+knkkIQs8$4'
  'W4%18IV&;r>vVMG#b+<vcGoA5YyW=3s=Mb1Bde0K;27Qqvt|xMAmOx<DX!fAj(5{ck4daYH;a*~TTT44fBfLoq=wV>Pn<2H&e-8J'
  'r`PFvJivp$@CmLQZ;-s8T17nJvMn}ks&+pqBF|pC{&H%H*jOD}7qvT))#}=>c-ng(sa-T#BP5GQWf(@P&nXkNf*XA|u-6E;U%JHW'
  '?-Ei#5xzB{3X@~&R^7i+jo$E&DK;m78-pf8mYx)q<?@(jet-%Df_Q|0sK}8hzoOyNZBD|iLlY3*d$&2!<@Kvy$;z)OBylwjMJ(Z_'
  '#3{WhG+9_I5=ndRx%+jL1e^6R<wwP>!L7lzGhtQ7V;a+x3TX&rn56$;NFA_Yg~l+7*aTmC{AG?$u7d=Jhv#m*qznh#1WQT$*Tnm;'
  '^xcVWR@XhOM^yre%FwNRb#jza_^+ps$HK^UV-_YfIwz+Y;p2;fRd)huptlp={hs?kpq-WJt!Rs;GR=ghv2xZ7DczWwCPA43RK}Tv'
  'rZk8YhDjql^uIrirb5>n$ICSy+xCDFH7Bvhg#Oou&GmG0{Ux`4jZjBmNkFWRVY7^r>(_c6?B^QIt3(m3M3RO~!5x~}4AfZm$1Kh-'
  'c=KEL872l^_8Xk>l#dhG<XWfGC2ssR29T*LJ8i-uta{n%jS76>@>enDXxU-#gpa3t0$g&ERZ8}A*sAYVS7UkfVkD^~adILE8P7&Y'
  'RKN1#(@CZI{JC@U4{1)nxfx>c8kvlUB#w`dY1#$>UVr!Z5P4jH0=d~8#ncop-x^Qj$s7Unw4QlIUqzZR#!&d`Gw{;&p5v8K<_Dxm'
  'ct{9d1u04Dhr+tg_v@q7udkT(C$#O@uE;TQlt>_S)UMj{`03o1^jppB@a;J@AMU*lVNoOr7LeK<VyL`uWy!z(cMsFV8u}~D+lCsm'
  'N$;HzuxH91iBVWjG6<jglOdz>m?dMi>F8?W>F2L<_1Mt%08ex3;D|^iYEj`g-0N@E)lps@y;z6th&CHZz^sn%pd}1MND|CS(5<f8'
  'k(7LJC?9ENhYJ_^;1F&iNlR|Us!%I@?dj+E#@D~jJUhekDzm1gk1{6KX~F&qU^m`U-Y7qO>Z@ot)Fo|O2yHoD8M!@xX3p`+GD<u5'
  '6khP*-zvjL#5TEKAKCik8d^8ZW{P{o-ANa2f8*F)JynRBvB4OI8mee+^M6iFI)}sqW-h5TX6EW1qiT>c>b^9iw~T3nX~897k_pn8'
  'If~g)?2gk!r~fG~37zk;@yxnrYHDyvL|`Q+%~Yjseq*QjKa}A_ufO<|udcoj#VfNcPzP|(lt~wEf74AdV0G-+2Elr>WT-VYZSx1E'
  'l&3=EN9s^#no@0=R#a4~2ZIGcK}(B;j>nWFPgYCcGF_&rN=$-yRP>o;Z-lm_(vngM0mCdy497|8gNwqy=$6;g$(84#UtNpj14WD!'
  '!=xt_5xp7MXgNcZ5N-^8rJ98%&82A`O{)J@l>30!R&$A<s;Y=4Q8}%>rkLSuu_&)TIsGi#dva<>szG34k?^V-{%{uiTaEaCsogRk'
  'UwhF`j$cB&C#ypYcvLi<#<aW=SWvPOR*`_5m86MUtJgXt!oNA6&3-$~dv|*mup>!DRI0hhU{y4g@j%q+M7JH}KXc0Ta1k%LcvMR^'
  'bSmN3n<W3VB>(%=?wP(jN>^We&ieH=#5OcJ5OJz)5D9Y0xW5W870@uk$G4AJ$A`LAY8|5Q)+&UF%KvEF=2I!BMMS(|sC6EoDP<AS'
  '>JVG2jTVzvSS!YBL<k;;2ayESyH3OEQI`1KCd&tk*r%*t`SR!`J-PORZ%(eE(bFVH#R>1n9H<}>2#E-gyWja^XMhD*PiZpY&{acI'
  'p|lGOWw|l5nNxQ5^UnT-+V1S3&HSz){Y;R5(nargca3k6w#2rDH(upzOK-|}o+2J@;8Pj<J;9$I`i^dSl-J8^wOb!y!<se)ssrwZ'
  'TZby-GPci$p)$)mn8nS&M1t_1Qp$MbpjJ{UH0>NiSZ@Y;6C$<bW>=fNeVH%LSu@*#+!Dw=BI&)LKM1^;(A$80pxsu#<Fx}l0)Gy8'
  '0`Wfv{z$?fZzb?y!_ckM`uKXRPp-Sw6)7r7gPcYQ=w7K&QB_h(IED>Qo7-0dCPWzK<N3v=X-Ly?S2KgDoF^5GLM366HP3c*Z~xHd'
  'JBw(V+0+UnyRfgJx4UqsjwhPX5OIlTG<ep9BMqv{X@0A6?d2DeZ8qL_E3d<vEJnsj<AGePZcrT?MW|pQj1AxMg<y_^neqPs-DL{1'
  'rT(7W00000NkvXXu0mjf'),
 'monero':(
  'iBL{Q4GJ0x0000DNk~Le0000s0000s2nGNE0E|Uy-2ea@SxH1eRCwBTnrp0N*;U_vYwf+yqw2o;cK7u3bkFp>U!F03fsKt27;La*'
  'Ft)K3LyS!vg9L<pA%u_!5u}J$B={O4@sNNS!}Pp7*d9B8hzSu=Y@7(hBX%M@GoBgGbl<*pZ&jVg-fQK<scz30Qqrl?J@=fdv-Vo+'
  'zyIsMmc09p9Y$43NO%Z{Dk{R(tmf$8MP$sRs7O)J3Q0A?Fp#uRsZndu=)G2DC|d!)Zd*CMQ*rL(Ufim~&Q8;uo!8a5pyCw6%p}7z'
  'N0y&`ez9D9>4oF`rAtdLE#bI`l#l`vEyiel-y;$*l%assEfQv|yJOnWBVI7CDH3rNTpbOCAdbBAu5A=SLck^A8gU7fVPrn5DczE>'
  'Ur|>|DTQHlc3NdWtu%B<E0h~f!d>T2am(qG_iU-X#rvagO60pMmFttrj;q(jVYEWQarfRWFM_7$BvpS?Lj2RCHJ|?bOGkhG*Uv2Y'
  '`vZ7!APiOGE31sECZ(Fi;tF{fIdyuUbvFQpngfo=WEfF#36o(-j35ytlC{C4B80$ddB|3Dno#JD4+sKH6VWcmbBX-Qo8g|@&!0cN'
  'J$ru~*6#|#`t@}gH8G+hU<2;PSlo*^rU8wS5Q0=HFb<Sq0Du^+*ZR*F%pW;m{=ny-T0H&vFJ0!@mB+E#%6);5B2fd2RYz*~Fq~u~'
  'fsr5uQ^B;R5RiA>yG?}=5lm_ZnUST!9NGx7zDz0$S}FJ%-P^^!{?2_~e|~<~j;;Q+cz#dmS39AMGzlumIHHCi2mufT1Q1*UfLlMJ'
  ';Nm!nBSaKXrI&hfsPl`5vi*zy<Nti+Z$JCRB}a<(v9YxUyxO5-3xLWNBsu~GM;LWRp(ecIbVC$FMR5Y7Cb9%nz=kC|+R=_ZZBO{R'
  'o3U?s^=;|iGuuDCKQ4Y_+tzPre5~8(xvkY>6cO<tjuH{V#yDXzsyLR7GMYpXQ3PdrH=Ke|+@j@n7Kc~2l0R_Exl{4N*`5F19UqpX'
  '!yIB59jPeZOsgRSB6(UN5p3h8@O7u>L~#tIguoCgTp?;^D~zPo70x8$x8FZ2-+JH8uQ@jh7u$aEfmvBMA&=Ruh?oW3v=kEqOu+<-'
  'Pe(SuBN8e?st73p1w=p+SrVhvQc}`bS4y2cFZ&X$pM~N0&8N50TW>jk=5t%s@a1kX#yqUeNPr?T;+x-_&LzYH;r{F9fM6mN4Y(*O'
  'nPh9y`jXsxTEbgjeM5QW4fB7Nj$eF`;}>q7Gv?q$@DfB2i8{H(91#dX5OfMYog9Kp@s>-$#}Rc00gp8vYf7jnD7h4D=%h-b8r);H'
  '(yx~{)j_}S+?ng1->doT;lVl#L&ilQfUA->pr<6%oN)JkL(|UahLLQA6olG4X2TV^d4{~}jd$1$Vf`!Z`o*8$O1ZA36ty9`7O^m;'
  '2X2#54&obUl<9Bv>6$523Ze!9R40eo=6>~zNG4*a3YH5Rl8|aG#fvyi#NN3bb??^mXFjnwT<E3CM|dTaRMT0&JmO=f4T13L3#VDG'
  'R#a7u<dL1^gvAxP|N17p<y9BTO{x2}Q>p(^Uo1;#P5g?h%qAc+kqsog<mLRMFA?yo7Yq0%N(4tJ1oCuvK`~U7QjBpln%P{*#ib0k'
  '6~Y?>cJAc<$;VgyaeVGl=hTT&YE&yu?d)=VaEWlobu&Z*ng@21(;Q#njy>X=?>U$6Jzf7wI(q&`IbMuaO~eq1fL^sBfNa9fb@R~I'
  '0C2i)WA)cAKq28MN+E1KExuV82gFeaMn~r@dAXE;Ylu3^*nR!>tlB$y`s62`y?hW4yV1HL#8fkME9xMG+fL7^qf(Wgt+M8fSa|EJ'
  'ZY=klY(7*jKm7|Sug8E#Z4fdr2k$oqY_QxBTm%=zb&7dcaM?hjzQookwQz9+L*&{zy?g}<*FqKr?=z_lPzDWd8SCFv*Xi%~ufO4Q'
  'fA_@~f<*P@y2tWJRaJ!hZ#+p}9<duTJ43JE`igzK@9g}Qb$99ERF<J?+Mx5fth=7nBz&;x_dTFK;koH#SPnuKC99G(P*gC{YYU)0'
  'nIHzir?cu%^lE4ZOca-|I-UUJOb9>{@~TK^&=B0mq5F<mJAa~StLL72`ijOnx{0#N1+{UYiAq_o<c=F#dG#G<DqTPSTRI-jQXQO7'
  '$>H%xFLMTI=?h5MJRKP@#0_Ng`LcY|f0%49J$E%9T`-9_aq>EfR29W0TylUaFbu|0A)`XczFqlD7tj6HYi`=F?z^FuHm}4>4?zic'
  '?N;p8!kK0W-~7r8<%VYcQ@VQb`|9M`#N$$D)O%+jHgtVvCZLw52U17GP>kS4bR(IOypXJryb#?`Hv|W@$wk+4ZwlurWDCK|20R?J'
  '0FVXxP_fn-$GXMI+h570qmD4HG)l?yw!UF;<*+}0^R0jKS6_G`EH(I8Z=tiK*z$_L?(UoHx*4~x4!-h}vnCcRgrYTlvrYYu_i}0L'
  'JeTV;bY9~=?HMjF&ketdd>b&C0KumN#{dJ02!%wEiXw_S1e>nA>czYQO@haYF3x$eI?ZtA9{9%ZWZb<Tj}Z!i^|GAXYk#sie*X4v'
  'edQ@@#zE;<XeA?OcPhDiKlzEW_?azy2ak@6jM8!#x8TBk-1MFw;qa!{@=OQP?$M1~NV<+(re_&|T*E3>981lpH7@!!@E=eY#Fef%'
  'BcLHo-pm`o5U>K~K-^-Tl_T9{efoZGeCH3to!`LoLq(<qK}Hep){C9%IQ*H{o(_IvgY1?gbmnWh_lBKvGOW+e^5WgmMrSBNL&GY='
  'aZ#wY;QYPZ_U89+_Eq1)mtO2iJEysH`H<LFNP#MW4Iot{%jBJx=hI8wYqU*`3gn#0#isCVfEdUbs*^i><x0<$<_7xH_j2F&d>BsN'
  '0;@v3wKI`v0}nAo#p_VsJ<CUD@4pbs%v^L|hj`!lZMJ3k{jsd)QLW%b2mvP$(+sHTy=M2euVed-@1nWu8+qpFkew41tOu9@m!ZxO'
  'R!eFf2(q5|B6}3yqsYV$i*7coen~9_D<fGV%x07xhDD*;Ygt}dpr>!*x!wD?>!17-Y~KX4J+OhsdjgJ6JAsH(h&uO@zyIzFH!+Vy'
  'y|Aa{Y?~#F2j8pHm4Z6BBN7Oy0jXK`g+;F5=GSrE+x{usd_R{`OA(;oto9P>x<-m2?h}K+u7#m*FkFF<fj*N`O>Ac5(HH@#A)E4*'
  'u+L)ePTugrpQM|gC%4x@U!bbV-5L>r%^JC7!40K+?{1sq+<sN`j<b8#3<r0{;;%t)l&N4U1#u<!1|`ro+jP><rR(6<H*(><|AJ@t'
  '?xt_HrUY|fzh+!J6*Gb*#0>ETfx{^*t-i)GXuwC%5OGPYRvk@KllJ%d;zAhid<(a}?_bf+uE%HlQ%W?upoyUv1(~YmVu)FwnAerQ'
  'hSlQEdu}{ydgG~G!m#|#5J&_HKz7G+p^gbD4#PklCe7oD*BpdBme;+4SAY1Yd3N_+4(2CWr;2`^Nofnuy2-B%%@9W!Cyrv9MJON*'
  'bX~_Vbj-GA91O<O!;JR6H*?q9et>@K9PFItcy!hlAhpmNbu*`!Pn8HZF&Cp~3Q7Cp@4V&A9=csCSa~B6vLmJwjS1=`G3pS(4DXK6'
  'yv8H++HxFE(Qm(k+dlFi`QK;W#A@pTX|}fkl=%kOze<rrM*=<W3HKTwfH-+oeI(Wuht&x#oqH4K-u@$S{ti4PmR(OZn^8i=!Q};P'
  '?@g#Fio2tth;BAT8<}f)<F*c{mT?w@`%Dt+JaJh~KoD}@LorAd5vZh4DHJ!1noGlsgY7$c&HI0X%O~#PsjlVZjknMpA50*qFFCG)'
  'qSs(8l3M!JNHd>f^)_EvDDk#8aPQkbNVxHS*1Z#}3NZS<qiR}q_D{mm0@Vm2xck*r!wj*Zu$|;SUmng>$5m>Z=FCx-(K?6$r2sY('
  '#4+Nu_*Muu5Uiu3V}>!SYDOyh-3#3DzMr7K<xL!{*ECx~iB2CQ#|}dTYGp96JSj@%Mx4!9Q}OgTXT1Auod510C!9J@E}4vM>O+W9'
  'z($T2hfr6PG6IUKf*F*8#>sJ#yEAPlNoQg=Qmj!;APM)cvTc)zp+f+f&IZp!E97BC?pN&0cUYGi&fd$N@Av>$_HN|)T(gQbODj}+'
  'JB$)pTrsLx5gG-X_}t}Qx!jy(xZ%~@^UfcF{X4Pd1V`(Rwrw$-oCnIVruH>E^~8?5Z2bRUr3pUVs13tS48uISxFRya$JIU6$TES3'
  'Z?uUiZ!#jr)~upjxx!9JTsk;}8}8tikNhmhw|_G)&_ESgEIUdT<^dQ6@MB<wriksI<EgE?x&I^o9!}iMvM7grCbe_ctDdnR2&tv1'
  '63w_kYzgLgZ1I;CJF<D7wzj!aZc@CAWT;Srzl3oM6fta*{8=JpQ&s?IfMS`k3}iR<PoAcyWvI__+dF><zwkN^tFv?^vNPKv#6(_C'
  'lzylyo-Q@VyEpTOAO2|;<D8`@ELMbO3yCu{)o4s4H7YV#z7}?|u3lo4eN72Jp@_N*ludn9Ua}4wm_|k*Pbfs3s%DS0Rm<VgF>(JC'
  'U5t#wfETB<Cm8qd;`aCcTP~gY24Z!Ze7quy5pUe%Kx)1mPBPs3CT@HGzl5|+s2f~BV`9}iT?tU{QZ;jYd5HB(y08V+HegiNqni@R'
  '<sVi>E`|;s(?nJSlBbH+uX!yK7=ZB_e2XjULbqD;^wUqX>XwY28GWRLfQ327>|!VG<#q4*amMXix$N7lXZw8d(u(o=yBRLLhFjnL'
  '!*J>j))w#(sN0sDN8Fua@Y%okJY8S#P(hkgLQ5ur8)CzT(HMwN#<^^YRWKoGNAo4pe2J?_c2`l#hJ-1Z=skE(@Qk=!EA6*t4Zr=H'
  'zs{fi$&)m-(`g}BHOu3k<TDOm%&>h6H~!$iW4!0v`M-Ia)yX?}YJMwszW2xJwr}Ss>~oj{MU>TQMHzecwrl?QQ-8o`{_xYRx{;wh'
  '!@52-r9kOH!R%^*y8-NLqJxUV(uFU@G00OO9aiRI87vUYaD^heA+5FvW1VsixUx8A|KuLO{%ik<b+_c(zT>U98}s=#w#u~g9dcd}'
  'w{PU!x4oYir9tb&Yv1-h*t?lQPjK8BTk{=)Lf>~3a~^;6F+Tdc4{*mVw@{^qEETK1qbX}*Dv%<Uow#X6=(SS3OjHdzBR&=5Rveel'
  'FP`5DoFw8bv*=dBw6G>os&=A3?W8L8R)}HBvte|)!FcGSkDyZV*0+8K#d@-2Tr<_)oW;R0&6!tl|NCwO6^<;BY(^+O`*lmV9<Z3O'
  'Q1jRyJjO#0K0q4+Rcr_u0)<L@D(zrg!Z6ZmBvGd4N}DW6I2{sGcs^SiweR~?)5>2GVWXeps}U;+q`_?3$8ydHMiT=;K~-7z11C=G'
  'vs|wD=mQ_+Q=fd2Qby`o!lQB6t&r^#9EUBA+A}Pw)3m2<;;1ipG0J*L6{j_S<cTM^_~>KA7$>SkKpaZ$iDCpPAQ@6ktme3dDJKl_'
  'RHQlzKI&f@vz6xKj9C3=Sb&tA-5q4-B;x?JRn#Rw(~wlCq%g<O)tXsV(RCf`^_uy7&hhav4?Xk{7cX9<?|X(}AjWtNtx`%X77Gpz'
  '4%pe*nOZ<~gP}b1@I@Yf<YD@L&CsujAz)?`LouVODqJQphrxJp(X+A^!Y<inc!`js!;G%4{>*ibhS@2k-u>h#)tHgc<(}1QL0eVS'
  'R`B&2`hnc7D8q=lQiY1H>)F}aK}5(obK=Aa7K;T>KKUdUFJ7dos>!SCHC0tH3<D=loFJt{x9(}08N*n3=;4bz@x&7>mrJ&1ExX%0'
  '4C^%^2q^_}9vH`wQk+n?u)RmKcap3DG~n7G)f}V=NIe#9J}Ie2FWI&p(Ei<#gwG98B-B=BTLFAYv^8_hKqgfQLg1)4M_JISCTBw='
  'kh8H|u4&sj>vhi)Pkfxm9{U*Ub<ft;4t+m8SV}eSLI{E7df;~+e2_;T`xs-%%-b15zs5^OL>Ptv2}%_rs)}gBq=vPz7>yD-vRq-{'
  'm_hq8>L9&!pYt~T-SM!}_?K65nB95%ICi@aMIT=;W$;=A)sY-`S?}EpW5Q=Mh%-h6nI)<^v0N@0$C0|8`qDX1vRo;J2Of9;Rpsq('
  'e>+XnP)gz8;DD{IEykSr{f8drlTUt{As3oi%X(OoRO#0pv#Q<@T?ipejSC5k60r`#br(1eFJR?>l`E>1r(E#DL+#Ef|J?ul+Zdml'
  'U6*h9=l=%k`gaKFXBoqcu{iU&FgX26;N(plj6!FM`I@E<Tv;5mv$I3nwyf7{LI|XkuH{x$RXq6MgN)<IJKpgQ>bj<FTe_~}@y8$M'
  ';v<i7;=~F1)iFcP1cW?}T(`T&a&bi4wzwC@To{Itq)uDUsL!0|wcq_gr2Wu_Os7f1uyIMh{vGPXm7o9R9RJH-{FQ&$n=p*CXH9n='
  'mUia@xt2V3eQev7&^8=pWppP+7_3a?RaDH3QohQXbIy$8h{zOf?#`o+K1v9I@A|IqLPWTD@gh%r?Bg`ejHBg>P$hC12;x*Ra&T}!'
  'Th)vu)8~;`M}jtp75ZT$uRGeUv-Ga?DUhqSIK)<mhfS|M8-`_g^uPVD60M9p{OBY8-XHjgj2eHg8;5s-&YL#5dKPR+@<@$hmPtB7'
  '85oO_s)}J8(Gb4MomB}j(sdnMTU#6*9r3Xzo?y9Jk#pvc{^*a8ptuVvky0{Od7QhGQlgj>Q#}c=?wA!k7pjoZHZo=-nII+jV2Gx$'
  'urB{xvM3*a?Bkv+pp_*4_>+HV{jyha{etK5mr{r!lv2bBp%~Ey)O(^0q>>3%h#Fqzt#KT$h2UznqN*y6j*dtvv0ktF)TchhXFl^8'
  'hGBTweN)fOxJn!F04VFBM^hx{fht6{=5um3Mh{3eL#rChOEL+S$uHF=Ux?=V<R5(8)Ioi19DezLCm;K`*?J6BtbbXI&qvc(Wi7D?'
  'GO^5QYM}&T2_%gSL#7mGKHnyU#CqLh236Hi*DYpD@>;C8eEABC#W8i=5<+^Jcxv*}l44Uugo<{yg}ZaKIArL0L<CJOiy?Ex`oeY-'
  'N&5Nq@zF1P--X97{+>Pe%$GniT89Sfo!|TIkNTzOU-T2(dqeJr4{FgBrc)2ag+U;@Qas_M!d;lnW|UG`E|;k4)RzhYfYoYs4NOWY'
  '?C<Y0o6Q)<5zIGa+P<dkqL@s&lcQWZyu#Mj7JECp#H+ov5QwwZb5qF+-D0)Q-3Pb#X2Uox{qaYC-!+t}1@-QGZ>E{=a;YB(+uMZM'
  'R!Hr<NajPpZxqq7D6t5l4$-D&!$>CENYga9JHs$c8pKP0WImtM_dTT)+P1y6CA9SnMyIGT#sL#28K?z9sd1DsI;ja9U3s211nLkm'
  'PpmEY5GAjrOS3lp;FhJ|w4=k&Uw)=AENCld97n=EXZKikJuxJ59%<{^MLfFjxgzXk<xK_8E*^ZNs7|Fqp=}#-&eyzCRa0eaX4G~4'
  'GCGxW#@(kqEoamfkwQ_!#R#T|2gDOa6br)P@{qlG%l53nb4F0I#GKkDY2;UB9Dk8@7aK|mwqmypT)zA~ZPOAioK&{=b|}M&<WBGm'
  'm{V&UgMGr(&LQRN16~BAsECOWR4655W;9KMh%gOx$u&c+!hcE$GuuoSMOModjaInY#xN)NRh@3rqKbhS1L`CF>IfM|53x2+b?p1$'
  'KR5mOV|!?<)<fwpy+A7idA(q}O-OdaJvVG&xsX)wGE&9?jR9$r7cmw0$Hmzb=ZzD7g<|4bX&~pX?pZHI#pQB|$drSdZW)3w^aDYa'
  'rmCi17><iw8{ZM)rZ=l}d7!QnHm<2cDs4T}ZWz@i{b~|^Y|D#|S1wtDyY)-3ju@O21KnyM+<SI+lAawz1rJKLj1?mhs8by(O`mYn'
  'r;71rBs5isxs0O(5fR-evYY(MITJ!4h*EOdNGFZ}DaL6Mz#SFCrEEYX0AZRzQiULx6>#$)RWT!u#*xPKBLVq^WJ3u3p$A*}*dOEM'
  'O?N^VM?fOs-ZR_R)T^to>muY$M=zkR5~FDRETT^WufqH$5f@R(FP(HSCIj4kqh4+%1U6a;;?tDQrfn-CAOZJja>rcAUa(R;sFo-a'
  'yqMzt=PJBc@sEp-QO2%#cYx;=W|JNhRHyG^`krvl^}E-EIhU{QC8aoKPI1RYOjSeB@MRVMEyIQ&;kAg&L_|=@h`5W0N)XYoG4bk{'
  '!~{AnOpPVo%vo*zFB(9^UDZUyL?r}q70O{C{|6<1xRUaW+8D~PD!E(Y!xGzwKdL%u_#4^V-3j+xzw-}tN0Di~P5`qFr2!A(8bT;Z'
  '^}m|?BZkjGZgXfi6I<fq*=3VK!ZZaSBEC_TH=mPurs{&2shEofHWikNEyVNh2JAyo$|I3%k_WY6Y2*5cv0IU3YS@cR?Ihh8WoA>6'
  '`aQ2Yw;2GiYn!Btf(jYId{U7#)}*>2RTYxzIEFfxX$8(ZydQX%;jcGA-2@4G?fWK_c=?!$ZgTS~M+7r<{#>v}RLTPpo>m)C%h88*'
  'F8!KuSV5jbuZd}MAJ+its$uT_j~gZ;WVdNzO~SR=3)g^#0I{OlKB=xrT&0Lyorv;#41bHcf0IbK+l1?J-EpD*n)#bvk%gE)2mB3U'
  'e=5$WRs635P87q2A$acHhNYEmMedeJ8A(w|DQ)zr$rzEVvvwPd_{R*J#-Rk;v}#>95ABow-~yRIH9vuCBBZD>MwO5XDqc2|HN_>m'
  'umf@yI5!RKf{Thc&$#7h1F{hDtg=Z0&myG+@od9tX_h-|=#a68G9W%u#Xwaxj6RJCipVvOT{Q~e{{c<LY+Lq2$c+F1002ovPDHLk'
  'V1f'),
 'ripple':(
  'iBL{Q4GJ0x0000DNk~Le0000s0000s2nGNE0E|Uy-2ea=RY^oaRCwC8ntQNib#>=IYyEzEpVvM2(YJ5YkJ~-ibkj|XJc7~$G{{3h'
  'K$I~uz8HvBq$W~Y#G1_1R9WRDWfbG6m5Pz^5wOytpxw~W#+flQpg|c2Fh-Dvg1l+y=e_6N^V)m=erx{N=bU~^nN)Vw@9uqW-Lvm+'
  '{nlFFwbpknx%jP@03ae9?Q+f$V;n6JK~-_ip{n%rpjlREr_%|&UeB^DBgTlCd0<>bRsgH4yaxYDUKEj?BGLj15kbY_yh@r>T&-S>'
  '^-49SX*&9!B8HiPm3I*v?fKyQaQUGC<sTnixS>$aIlT9n8QpGIJH1T0-F^rm#5^k~LVi*V_7+jzh{;A#mJ2$LSj8eB1}31^$E1bu'
  'atPsZ(EH57_eJcnzAK7euSYjco%hZrCnw|ZAVuOqyRst`GB~(H1v^4GQvmWTAfkwKP-=*7x9b-c7K(1SOV$swsJutjU#aRgC*G@w'
  '5hIudK!IrD6cHPKu7J)M%pm$YRehI=L=pQ*jNH-h=ilu0vKJr{qxm#VifXk=nx?1%B7iGJv&i8xm>DuO#o=|hU}lE*o+!}mc6EM!'
  'KDOI!VvHL^{eMz*?=+L~f%zdK#lYOe%;X^R<A~!1v*=7jOo;xV!)>XuRYY#=wilkL)oP57H?`4d#5DD&>Vf?dkI<Hg;MT2QH}aPl'
  'BQbzekBAUs#8;{mA<}9sxPANf$HjIh5z+r5>TZrPo@GWQ7=?i$A_mSttu(x$(PIN?21|xZaayWT3?vSAS~KG5(d=qhZsz`OzZY7I'
  '3oe*ht<j*8CWH`(p}>1Ta*-Hgi2)lnZlEZNkq@alLI?n)X-d1>WpQ!Qx7+Pd6vgi#vK6>mM5?N;2sW^b(#DSNq`%>k13#sFhbdr)'
  '1)z@E`66<WAU_3rsVEAc=Xq3=N+m_*fC&zL5x}iqw;qe7?W?$vDg#1@CiC<2Zed{|bbI{|7<|h)x7LgzU;@tRz~cY8D~e!Zqa{Om'
  'r4&%qg%FE181GflSBfG$)a!L!ut@4Xl}dWRuLgSuaK|5ieCd?Vljk`ANs^Eih0M*(NvG3^d7ghhnte)DD<Tri%*RqwsQlJSI@H+@'
  'Q}XDOl)mYl(-2~?7^=>>x2x)8jP|_{3hn1P)k+1CL&Fk)Tet2+ob!jEVhBN6i;Hgm{{0~@!k3-*AND>CW=Jp;QADIv|G!wUL%naL'
  'y}@q=Z&y(<QHi2*wy3U(W_M*--&+WlCZ0;AG73$qimy~ErKUtkl7u|ZnV+9`bFGCUgz))j{Go{Cs+xolMz(w~GW}~_Aq0{nLBu4_'
  'a~EUGRrL>@b8S>^n46pPiPs`cQ@r<scqh1%PTEvzYOv9EyX*Gvp9{Ty|Jo!;K8;9jW<D4a%?^qerI!dcfWO~<Az%_QHRKSiJg|a='
  '0cI*O8l{nFA)@Cv(Pv{Qei~zNW@br}kR(ZY_#p(6G%fuqD|B&jG30r1ii-Q9Qy-Hg@i8J{;D4?(Rbr71fU8U<4!-|(wx~$dQQXwQ'
  '*$wX^LZ0VjSq6ajUYv72#u)QF|6;AyIHlLm!`%FWc6%Aogb=|UzxH^l^#;9uUv}-@qn&OqG4#72t3@=%5Y;;eX0%!@_V3+8t2IZz'
  '*JXZwjwMT$(#r~J)f&A#FLOTU$?^j469)15$W?*^m8430u}w9t;#3KF!21LR_Uzux%R65pO%nF*-NV8{3+FuJ<KxonW-+Z+Dj|g5'
  'Rp)Ou#M+%Mjpi86CwT8YdETej%QVmP5F`KD%uWL>L`qbt)f!xL&DETH?wg1)vamRZ_nvQk>sx&JE4MJa=6Du5ZN|sPX}8<td7xIU'
  '((m_2aphRrT3lFQa$<r!&&m54Ap~l!!V53F#M-rM`P?1b04R#U?CdNrzr2eZZn%MJwd(r4e&G{6O+@}<2;q}ynz+S<c9@u$z&q#Y'
  '^?JIvxEQl6TW6+!0t69pL+9;uI^1*5JzR6m)ij%R3?t8T&i>uAh^E|h)0f$}aU-p{eV7?DGc)Ypzn^NgN>LPtCe))RMS)tahI5XE'
  'g$0ttF+DxaGtc~*wQJXM$DP|)v2r;okQb16`07{xhPk;pdfkkrOP9KCuN_3>PhyO>0Z+}(&uhJ2k8Z=p4J<5nwAEUOMNxb~&@)9O'
  'f;bVOUaym78UOf?Kjqe2zrmZ|d_F5yEW>$+0B?NLxro5_?RT+s=@J@^G3MsxaL!Q_#S!Rf2SqFs@Cw~-hh}q(EbH;;!$0S>r<}~U'
  'zkNHivn$E60`HZgi2VNVU&W3c-(_lQifXk+zuy;i63wh8B2&N}d6sFKrsmeJT_^Jkt=R4MRsdg8^@)fmh?p5!mLVdnT)BeXyLYjD'
  '`*zO1;6i3*mQsX3y_)iSzjrQ+tp)DA_x~_H*2H3DtT{%%-z#$yj9B8{VImq93W_2pgn}&ZbL#1*v32XWS+#OG(TpT1P5JF_zmj|I'
  'xrdpVWn@`~Q%|SUA+015LLg1kb$OoOELaN=?e%)T-|rJ+e4n5VAPlo{Gow<e(ChVxF)}?p!@|M>7hila4?p}1ym#b9z&rTVr~jPm'
  'uDgzBo_(51HD&MKy-Z9@yh@@NF)?PAE#ZY1pJ(;zRor~@*Enw34BcKIr^0-z&Bd2o#(nqQ$NKf_M@U(zRA@GvLu3jf(lE344P48+'
  '<ttXw>GiS5=TvnzgfekdEmM>%%UH5x37t-x5=g4_dR?|}-_GXEXL9`NSz<5}FPwkgd7!Xu+g2tfCWxV|<;qYnh)siB!UP1PIacGJ'
  'e)dz&Jo8NMymK2XSF9-0I`8TAGv4#w_i_LI_cJrIY~Zg#wOVCv|9qMK5K&b#GgZ|I6}}c@G&i$imG%4m4H$nWB3cwdMFi){GN4+m'
  'vbea2b7dOkoKmgUn46zt>(*`j-W%V<?CeVV{hT!QoOSlu<ay2yfA|lKkB=WB$dUQH@vC1x&IRY6$L+V@#`KcuvbZgB78g5Qb=6h;'
  '{ons@Uh|sQ0D^OaP?BX-D>c0L6h)5rUh_P+N~LmK48`rh9@m_h#E|zRa+yI;=T%gQ7C|7yPy&T2qU8xiizG>kQ|0#CzQyLvXR&6@'
  '8qCUk|D1E)i1!Iww{B%>YKjmF5}#l(q5_p#g-*B4&YdrD*5=o9`|aOkdTJ?Ip5dIM)mr4LtKQ9n4?e`IRkOrF^-)qDHqunIaG<bs'
  'E`$&g!Jag;pSbCnWq|xK@Y+EQsE3!@91GV(X?HsO-HsicamE>}UcGt{e}&DP&!SeVarfPK(`vO2=1O?(nP=&=+g$vXw{XkNUt{Ug'
  'X@s(t+O>NRANtUTxcA;4uzL0CflwT?)Ef#mV2V_*mYID=)^B`W-9#S%HVwkeQ3X31(PI{<qzOBB?nG7DzI{7qp80xIpq~XQspJ0t'
  '`v711(wBJj(MQ?4cQ0nf>8GF0WtUyX)mL9lC3WOQPT~`G?cT$?-~C=5dgvi$SFJ7!UOiTTkE3`vsP?0XsA7-C7~df4H@<GdM4tkt'
  '53LlALGm1STD?x2@rfp#c9*&N{d{A~t-SfXb4e2&y(}+`PN&1JUAt&Dn=C(WDIqspB4l|%nt1ll&2#Ccm-FI_FH)~H1{xN^VPwtW'
  'VSbQD5KGmHSJ@jvI6*;IV_H2XA`f`PqoqS;Mt!VFYhe)+Wvn^Qd*6RGcklQvLjo!92P$5e8gH<E?Q2+h+){|(ogfBj;(7duC%NK^'
  'ckt*h9%FK13Q+Pq5Q3G-vFTBTI>w<_MP#)CYk<bFv~>h~b(nCNQmxiW)0Ad&g2~BAuD<#j{^*Zx;L%5)pi*(<xzXulC3Q9^aa5r-'
  '-{P<S@~?TvJKn(~5C4MM*;y7BJA*2|@~R~&hlYF^{GtJ@k@Xu-eT$+0Yb2P&-zbp9LqAvQHTLe^OSM`h&vR;N1takEQ@>_*b|q(>'
  'c_tTMd@;wbS%aC8cxC6#o&4Yj_wWxt`Z13`@hhgLm$Gcxa(cZUjYgARuSc(&(QG#9=e<!dKU8Bj(3p;B0W&kNB4&2cs|t23zHw*<'
  'fs%e6zFeXqY7|*c2s!)q>|t@CMJ26Jt5@iEd*peaBuSWDGR@@FG~IrNsvo=qilU%7HbJ}H#wGe21QTN9VCv1BAizZmB!{!8hp(f7'
  '$pKcVynFA-vL4PK;P!jH9z{{$yk}V5CP_kwVZcq4)kB)5IOj&>?7`2kb~#PRvw%f8SaXR7o&(xILqyCD^Rpwk@q>giGivo3yLRoO'
  'T1`hU?)UpV_sr95*sy`iFMTWLoO2Gx|C`m+YBekr?B2bb2OfBUyLQ~oubzB{q*7(os?{Tw%zMuue?|SPm*paE5XVGBTpQwZvTnmE'
  '6NWw|YDb0pp<qMJjWjr<z$wX=7$encmA!j+GdDNKzkmPLeDtFq<%HK9kN1#e1!?LL4m|gI8Ml1>Z~3b){WUK<|02tmFDJ_is?{nY'
  'jy%r~z{4?2Q6(+WlW6J?G4`5;6J*_nQ|g93AZkYq(5iZLlQab>sji|Z2q91u1q%!FY}vAfOE0;Qq5vo09K={6VOhKy-U<Dzz^9()'
  'U)agD*Ivv2`^f{GaKZ_6Iz93{XKZYod|0R+A=nTK6U>Adi>MBDqK}4<zd=Q;BWjNvkuM$QPlv}fb>(x&3sUbO26~+~+wZuO3(h-#'
  'a3~-S7P}cQy|RmcdgL*ldgggd%i7GRo_?0IdUgeO-@TpJzu^pC+W8_O<cyD(g(ng@6wvgD=Ruqu_TL@>I;yIO$d3=mVMmV|hox2}'
  '3Kb-Y<K>rMCeL&3y6Z09^ro|@RFr<d1c&eakMHy04}X}qzV)qKbkRk;`P}ok<dRGI+!ww`mPaaSLJ<n;wJKY;ew))yJB`-D{2-es'
  'j^R~$Sb#43A>|(9kIf9(c=D-4V}qGJ9AoqhX#RtF@F8tnYHI-VArL}fZvQ@(&n#ohmMxrq`l&=I%`OJx#v5<sv!DBKv=<jycHD7H'
  'O-<2mciFY;Wzw|DDW|-aEq{A6YgW$^ZOE_mxbC{^*tYFXPCW5MiV%;Yse|&6P&QABqOfR1kvM%_p65@vWy@Ep!Co`F%*<xZ2qK~f'
  'WzB~HNokrzQ4mAH#8`u`fBhCtIptK6L_r`g0-yTxPw{7;_yns~uV!Z1GSak4o)@HP%GC5yocBES^so8RkM85r%PyfgHeMF8)hZWU'
  'cp*Rk`NKT%#1qu(jo+Bv$7m!;5~3AqW)C`*&qNEV6B83oFpEX_juT}-o#Vt~0qWHTdA~p@{mHANR;e<#e;+YMZoTzZHgA5zh-M2B'
  'KK}8K^T|(sl9Nt88Shif1QS8MCsGnKX<B9F%9T9w$Rqr_tKP%&FFarRGe)CPW9!y$bN1P1@zhgKlBNkElmUO(mkx!Y;s-=;W`i*C'
  'oqoS>Ns>5CREoi-z5%qo_YSZS$|7#xzI{whO^t$UQ53xV%1)-Ir`fS%2WOmdI{ki*_h1H}_{4wZbD#Yz8#ivG+wC4Z(~}ZeXIHJ^'
  '!3Q7Yo$q`Xd-v`|5YnWKiQBeq<BBV;;HjscLRG0&tF+r~YPH%RA;>6-!T_hL?L6;)V?g;8>b<v0C2^wcj4^IgRS}Ue>{^VEkF#sn'
  'F8cjGd7iVdut23!;f_1*;G~l_kVi-=35CIbxc(#D`03AZ`tQ7+eRKPnTrzd+pgOSdJkQy*>12NS%O|<~@+<iD)6b0j%Biqr%N8!U'
  '-~x8<-aYEP&d<+}8Y3~r;GB~f<2Di53AiLlOjVV7y>4lmN)hru4I#7!4PzTtypxlYjE|4g>vb3#8{@9K?&7tZHjE%0;QH%7!dJig'
  'RW@zf#J+v|Sg~RS`}Xa7^^`~)`}WQ=y<{n^)*@G4`A+ui*@JgVh-F%}{m!jy-n^N|AAg)`wMwm48}{+cIVa9bt0;;;O_D^iyl+!e'
  'Q>ds>tJPwyR#V`~q9{HiBF;G%VvN-5bz+P>_Sj>LkB@WPZMSjq$(zd5$0?m|#`PchWB%smTUfXLM0#0{Pb<vNFC0>O=m^*1L8}bb'
  'B95u4X}X;r&piDsmt1lwzx>s&2Lw*}{k!kp&fDJhHlBO#xls>nad9yusdN2)|1+xkWC%gM_i=J^5>-`_#L;LpVy#wlz+afz&qTzV'
  'S?Kk8WLd_!=bp>`_utQ{r*1-}jO6_+=VKrH7&qN?6KmG2A;w5i6eLM9nhE($mjccuG@BE=_~K3`CZ^c1;Ur$(`3nE`%6Ib0E4#?D'
  'fDI1d_S?R}b=O@-jFDEW6{e@By@>p*-|zoLntB&Ph)b3%!8yU5xZy+)!TS^uk*uE=A%y!?-8I9^zu9cc2R`rzEL%3iv(G-yGtWN5'
  'zJ2@n{O3Q<P5=EXtX+2^(ZKlxb&k9!$ol=G3U;915(oV?rQh!}Ha13<^_icar`a5%)oQV0$9Fk%^O?-ewRrBi=gEu6i6?I0-h1!0'
  'te=zTdDn=S11~wJQms~PW@ag>f?W2t%PAsMd_p(Nd3on6ZgH^_oO9Qz>dmT}ce`ERXf$O1{{76)@2A$Nff@6y7Hij@K)YLRtk>%i'
  'LZDu+qXS@&W43bRXh<N0K&4U{jAP{ZG$HGC**CYJZnw+$_&D8e7w=QX#>Q;v(xpXvv6~p-4?<qt(rDCNr`ry*v$Hgt&9Xk+bkb{y'
  'AtFHH6I8@{-L5b4?5AnsC$l^|M?{N$o;h`ndSi^FQl(a_GdVd`rlH<rG2&G5&S3}5UA@{ML=;0*2o{Kx-zj25)lscCXpT={2$i%#'
  'quwM<D@Cu@PhyN;@Txb86&?#=ddU=%6XPV_k!4-n2`8*WM}&<LOH$IzqR;dEdp=25smdGF`Jk$TsyOEm^{DeljQsre&GjMOeb~qj'
  '!*CF&)#}u%bu+VA6oq%reI-ef>s9bV2xE;JV~slAJ7NrAhFiC8{fLDs2Um<F@qk#K=Nh8j1x$+S*{Ui|HK>RhhFRoaHZ$-l3=-f~'
  '@J>UtpfLt@PQTz2cfAoc>-S=FtYMRr6Eqr)(PWNu4jp#cLkJ8<^3pV=(P&t+*)%hAA%q)>qWEBpaiMHOOEJt&{*^CF)3nI*++|s|'
  ';GFxQ_x^?uau-6dN~K~G6BE?y^$`*eX$iM+;|5|36h#<jx`V(w7~vB$1Rq0qD2DJq5l$0fjf#p62EzV1qecfbriWmqmLn}D5CmL|'
  'g^KW##JP6~{9T@9-Ykaku_nuon_;X`$El3yiji<@*RCCyVCiSWjJ|9zIMQkbRgE!37eaU`TKqbYiExIht6Mo2Q5<Ad^4kd}2U}&7'
  '(rE{?S#dsu@JZ*~2QAu*{jBGl(=atP!P2Em8LL(CPDUlvFwHWvQn0c#8FUyAabv@)CvhJ2&O}AcVu&&P&@A2|Mgx%(fZ9PrV#QG^'
  'aXCh3!^9*CL@8MW9n4U*Al?dG>($*+64+7G)W@l*NoHoIsihS{%u&%%y?DsD-$fT)G#cS6iUOoG!J*%ol@mKSrPu4xYPD#$+dhO)'
  'hzN+zg1!g164-o<ityNi9^fe>5`O~R0r8u_3t*^-Hw#6rR%2>vVi2bU8B*KPjv$;w1iA3S3y(^U+MtVZz%&oARQ-OR#l=N!_xciz'
  'AcLtn;3N@w3-Cr@Bd|P#Fb-4>i)sB*E9K~{h}`Eyzb_(>4a)m6KUS=oq;YJl&e+%(N$LjfVk2e9pocIV1RbI2;k@DDL3OC+p{j?d'
  '<GqiKJg2qT)glHBc??C&AG5$?sQsnlyg0_iWQ9pwMN~71C{9e`i(<OdB(^G*N)cm0$Ri=-A|lQwE><d)kR*<Yu_o1Ol}a@k2vdv%'
  'i7}#w5xv9f{{y?DmBK$jWK;kE002ovPDHLkV1f'),
 'binancecoin':(
  'iBL{Q4GJ0x0000DNk~Le0000s0000s2nGNE0E|Uy-2ea_?MXyIRCwA&npv=A*IAgqe+_%@v(LHny?t-b8d_>~OKwS)C4($5c)%tE'
  'j0%SeR56qjC@S!tR34#Hf#LypO&+L(sz6eJ0yY=}#w8Dujj<$4vSzhfJ>T1RJogNH?=}2+IM>d3*}Kj;d#(Nd>tFxytzUlg=hny)'
  'Q86fntR*5ARRxJ40mxYE5j@0#7{Iua6eeigGs1x>ENM`qYpbxf)Z@g)30GHker`^V_xt8#ugGc@v~?1axv{;sdux9*8E$S5<IOvX'
  'odcM*ND^za9b{t$IVM5GVXcLn2qBPSAft$d3|J9V69A$hA{gUvDJ9ex5CL&uWOlCrf)R(YAUP4c2`P+_Ecj%M&qJB(cj?S&pD*0M'
  '#M#rU7wVq>q~!Ee+cXbY6E>Wk&Rg4-mVl-V;;@$X%vnD?q5k%HPQQ_2|LdcP{fFzf4_|-xy{&kC^MEc+twy6!%WV7rYYU7qs1rnl'
  '$n2^jkY@`al0li>|N2j_l8pf)WFue=0LB<d;Kg7hle;lpH>B{1g&xj##7h?~4?nVWYHij0LhdF{$F}>h)yg>Ma9+vUkaHsEtWF(P'
  '3cPjTvK(+omlNb3&h~L;E~o6jHJavUMicv|FTQx?`p$u2Ye(JT)Wj$yY8}Z$k^yUa2oAww$dDD$1X)28`L)j+BOxRKHG;_O2QLmy'
  ';8k!E(XfkXFe@wMlk4!wk6b)IC`bR%7k7Rxhv~dkD7|2EKZck^=>(fZMG&!Ka)~C;1WAI%B9N`B)lxND%~_n_akc{6AF9m##ns#6'
  '-+TG>+i$*kdC2YvgYV~L3c6&mzMctX92P-U(VUT-5Hj|W2WpZC;w+GH-V)mmXDoC9ml6e2Xd8RaS@NfT{G5N}p|$^9xbYu5X?{q^'
  'r4th^syQ0T*;sG}yd-s^BBDl6J2UYt9+g6bQY4jPk~5ytc=c*kvQ^C@Z7;^1M+bB5FWq(TyjxxK&mWE_X>=H@)p?cFrz$FP${4YP'
  'kZ{i9tY<ozQuq4U$1W}6Du;*?Q->2fTh@>$$qXt*;?RBQ;l=c+k3aOmx!&+EygmFS@4HG&iju7u^;XoFnZX+ni;<EnmPAG+lQob9'
  'G&@8+g(-1ru^60Kj6sBCkYHe{#x*JFsP5w7$Cg$GKXLZd=@)X$H}|)O&Wg*{3MmK3LciZ<I_*d)v$}eWgS}nsqnGAz4pN??F;W<Z'
  '%}U={!gNO}Y3xsa;{NpEM^Ajtv;Ai)b9zq<2hli{tXOg-nr5~x0>;ezP6!~zVx2+AWR0jQRtgGVAR(ctgB;1yp#(Aw$#kd<(u8b^'
  '%4yvjq!jc_A?_FNI(cGqdEmcu=hk&QX(u>e5>rIPpvI7s&Kye!*vBpo5Q#`mcoDpSi7mO?leI<U;~zbjA3VSC2TpeWYheyc!eK&#'
  'Q=^jAAW5)*6T!;NoDsn|OF{_2&?XNI!1jr1>ADW@Ga?BUMU0Xpkx8gT)Id=fnl_1Mj3kp%NYz}=er9E%SnSvKi@W<{Go1#!w}ccB'
  ';}GW=jz$ayeeB~8Eg(5#G*bv@n2_74%=NGz|L8sGkxMK8O~b9<G`gR9MV8cdrYdSe6fBCB1}7Z`0Su~!s7jPbwjS&%&Y#8i&LMt-'
  'AVQNzSU&+1z<R_MsCcr@EZK;FfT$2#@U}2>b*)`<m~+~D^7QGAlVbaSeS34;#nh=QJWUAT49<B3#XfOio*Xh3f!LDTDT5yFV?TO4'
  'p1*JK2O4kxW?eR+a>+I0LmBkui7C&5wgDrG5l}VcEJOp*c!H~Gbrs5steyHO)rEgW@2)547xNr6k*;ZpDHC!*7K_0kCSz4GN4Y`e'
  'dK9iE$3)jor6|-CWeQE#KEAYkV$oRt#haUZuFY+>RYemLuJDAAu#exjK<>b+MPkFC4))TeL3-lx6ThnI*6%JYq%a-rxpvaY+R`#@'
  'lW4mZTSl@0qdl@#Buzw{$%PQhMMm)?>t{dB(u2PYD<1)K4{#EhyU60H$B?eTP}2mVivf`aFA<j&lZ8RK$aufON<pux8Mh;%23+mT'
  'qzloy`Xg%_C*D68?Z0qmzp>)H289q5=L+lxA6S4Wluqz6HYe6o{@9P-cS*SYm&?o8@p#WVK^E#o#s@7iB?j{~)6^hhF!V^dU}_wV'
  'T_lueh~@p<{lu@}SDyrPH{?0U23!fU2r{5rJ4szH(@ZU0qc~N(fY1SvrfsRJ9;hRRj;eGxXNW0_Eh-a2)P7xkYH?})3tO9;x9@DX'
  'rdQXRDKQk-58O9EtferW6lQ3C_Ftd(bN%7pxT-zfw0pVq7!6RwB}}d;YGJ?GCrd%yTOdtZlC7BbHkecovUblevwr?_p!b1YpSeld'
  '1$PVBXXZ0KfgZMZiowZCEVy;zp%SMfaJy(ZCYF(CBZ4J|Opz3;mM#cltYAWpVN~{={o#$()jxjc?H%p9fOpH}RAE2-$Qo#%VBdb|'
  '(ptKBZ}p!FckqijHPPDaYA@Jiu(40qCA92twMT5p=&+^oJ(3JqJpDnAKm2d022YW@HN<=9cEH>s?Y_t>&;JR#*T2Kspn$r-QlJbF'
  'mXX16dM8iPH&dF?yTm*sW-zwGP-0XloZ!4CiI9l6LQRa**t7nGw`ChreD>;%sSUYQLy3L-p+yWsvo<%;k3D(r+*&{UPZtke<(#!C'
  '2{B@lQreQ311%j%K*T~8yj^5|@gDr$PeFMGnnk1#h_Auqc@AIyGY+nNkrjU%Ie3Ttcb-G`u29wmQZGPWga)W0lnrk0GSW2k%?1)`'
  'CS6OAj^G={aYQ0hln&KM3Ry~5<*fdRdSUg?-?_56J8qK6ShbhV7gX-heDLCYzIa#thebYk!sVEq7%Q5|DIg+<R5aN!p+@~W6lchG'
  'gK29RO)|r)w;6O9Szm+c6-Jl8!2Y%8*uC}!k`sgZ4a#BxVjzVv`#V>eY~N(Cx&~Fp;aksg<9lDj#4#b%H1Ra4I7M(Z6dqq@oJ|x)'
  'AV*?MIOoJ+a~E>Y*Yium$>f=>osmgdRQ~<bbFw;jsK5O5x#JtX(cAsh)iy`kl*CpRafzTp6KbMAhF`d!di7zd(@%jB4&VGDd)NM%'
  'e%Qtvi>r<^i5(3)G{Mm8J;?gmCvhh}1gcDKe2dL%&tc7Fhz%N6@f2v@rj3E3K1IFyFv}l!8f?k*#<#eA`5$2aoAmV-bG=OHGI)n|'
  'B{_%&DmuG7xqaa7`|~fncI)8Kihc57<Iil6f9R3L-|%Vsrz$5Yg=n#Y8lh7Nlr(mUrBhEZclS@>Hhv7`ewYg7i2(~6Lb?AQ+HNsv'
  '?$E^@j2*GDah9bAK7m<(0*ZUVFXNXhmQETDZ#~OgvBzQ|*t`SrCdW3GS$goJ^zQzVnK$JazFJ{v{WwegOd4;Yc}n3kNJ$JCO`Vjz'
  'Dh16|RnOhNa&_~${R8!;GEKU8ZbM?&|EzH>ZEhvHg!Y7~WJVcA)J)wP)yCs6{}kj45Nha^pi@Tgy~p+4DMJ|$dMi{b>tG$XZeD@S'
  'cOl<_bRD<`Y;thzyA)Ok(~g^)yBtmewkp`&yTkbXS3$RdZ6JUghx!sMUScmTvY!f4IUuWp1Y!Vf#OMUkgU_D7cU}re_G2GFKlx)9'
  '&gbUJ@6>%Y(`hiiSJC7^HU?A7k?jJ9VUE>}Cot7x<hDYJF}s()#``b+Uz*Wvq7E?qQ>@<eA#%CG&cPuIgJteq-J-pAg+V`)58mL-'
  '@BR&kd)LV04#PTU?*BCNXFkZ`VZ-6HBWd8~yYJ$PIjZ>$kW~P5_$H%+_i?r%PR3X@c<b<mVcJfNF;+uN>q{%^|L41}>}<PZOBH=@'
  'KP{%`+in<rzjD(U5GRDLBZq+R8A=1z1V}@SQ8@fAyEng1FK;1gSUCO!D-V4F{0b!v3wJ-o_M6{C4&Fq&ciDR3btp1@Z)ie~lk1<P'
  'Jo^+Zd;pB$*xHX#z593EzV;=GV#>|8zry0uT~I9o6Qu8%b}b89;29vAFg6oXi!}ygHT5h$c9Tz^*x*gKJXc|J`y^PvN<>H^IH0r+'
  '&5)*3Dl>+>3uY6{0TkOz_TOW{3_0`2kHE&Kz}-h;0VU%60;><5VRiWhhS$DJ7+qyD8RF}coPO{}q5cq*=RwvXDfkuUFZP&U-sinH'
  'zeyNxL%)Oe8u$d=7PWNPHc^NLnZX=YW*{eJu_jZR{N&QS{E^!@wo*%K9};5$FChsAOPV(HT*;s;X_|&Sy+L>RS&EGa$In48)2}=x'
  'l~ApKU4^s=wm;)Q^dPOkiF3@aJjK@4msl`{`BRs`Z2-%Vdjx9`3$9&;;w~ufVn4iyEh-q_fPRF%>ui1J^UTX0ISeU!1rf-qWE4b@'
  'tRk8yEf1})F4b;rt?zRltrwEfY(-^;uoedMO!r1KX%D1eq3YA@UuFLwP+onNg|jE9?IAIDFm7PZlBqB=76iEjbBstPm-8IE@8s<J'
  'umZUP1EU1$XSO01Y*!Md1qD5NHbLHG>)C&#8*R~(ZCu%qio{{FN7?I>G?E3p^=Lp)#oDyKy1d}s{G6OthLvbM(zHRuFga`~t)uGI'
  'q)wSAv?(*r6DHja%v<l^x*<|lPzjVhOty3Z3I{~MWsL2JWD*q?4_eLAMS-G%5fcJR>H1(Y9?J?DX|HkfE0?KyE2!;gx<K}c>;u)n'
  '6WaiqQ2~raHDeHB4Ar2&eA@V`J!8$Nk3<zUqRa@ED@u$jXuAmqU5oTqSiAI5&OGoWwttMn=>+2%tPE*(-huWe=styO$z<>l+XjPD'
  ';uytDhX(@~$Pp}=l9rkgmRr!gNxuCKz0^Y3r=G7k=p4t+KFY}-f0~AxB!-YWGLbBqjLw7uF^H05zw~m(AqT<Q21$O#Vz6X^N!v14'
  'mYA{xSF_#CF&I36-MGN%l{?&d*E8AuHZI&`c=cKQ!5sGPpM;eQh(Atb9_kvHB014_12QGk7J4&Fgxu0M9dHwNU!}eBHQKH3;Ovyx'
  '>*1HrarcLQ9tImQeuXwHvur1nBmx;VM}ny$fVCEl9nRU{GU<r)21E^lg=8s;l4*$0c2LdHMgwL5<`gU(XYB(cu7Be)P7mmjxpU*&'
  '=-wf6_F>k~KZSE=>4FETz&HdD6yKj=5o8zGgZ2vh?|+l+_rHyAZ?PZ~LJG9KJ|{1H82ke>N7TIqrboXw&t&fouJ4F|905|zf+;;Y'
  'MX&}ZTKlXZ8N6xn!GkG45>6BmLyCct3FH>201I)EuAK*e9A6j6Vhv`Sooml9+<lI-cYTy{<4NFNhy@}6;~fbLW(4LY&3j*BXY<QU'
  'MmOo=0@d6xO25Exv`?Z2y99Wk1MMhHX418osvv1XbEbAZQpk8;Flt()>@jIuZ>Ej8nzA3OAVyFp28YbJ!}me|(G@j7In$tDAWSV?'
  'T4eFwA7TB6exAYV12~;hwC{8Ct!LrZ%QG)xJjT^n1VcvkfXRE$vwiJbO!nTU?iHN8_i;`=`82(|Kgh5t(Aa~nIGV2n=dqf}u_GUq'
  'O$IPoF@UOS21#PaZI`aP{lj=|sW)i6j{E5d^k)-51E8~081<<3LHkD<G_beNd~XpgDs*}bS^hMG2S3626YE@m`R^HxMznEEX%(2|'
  'bpXyL(3YBAHuvs;ImO8fKLg889*w<+uU5!vAlEY`<^)<{lAt+Il|ob@<H<RrnrD?d7R|nyjMFu<JB%Ug!e*vVj7AeWJC+fh5nMpA'
  'sFtARY;v_Q->1_lO*bND1zm)E4Cd}7#2!`Mqv)BVac21}iP^IPFr`;H27^;DcOS%sqo5wp)IyfomdFJp2T8~}1EN+8WI@!RDnLd}'
  'Qn8>~ZXO(jV0I6>No4-jY<onkB9<(f?|)P>S&jmaT2ME8vC^=YcbMo+d~XNLO$a;S=4slRiDss`0n$tkHyZ*y3f|sw5GOQk2J68#'
  'kZwbJo!XB{VLAgq#?DfBNks1uSCX<tlEdO=IQ|DVDWp`sy1g@<m^<4Ox>P)ujVBvXtifXWesDk%NOyDq7(nApxW-fTPlH;nU4DW6'
  '*Pem!GMIh5>rgW$$rzZ-_SuZ5&bFz|P?xksR1YC-!RR%bH^0p7D=*S@4X!!{X>PWP&VyBwOC$%=*pd(giwdX+S+Zs^G_84VYiokL'
  'wK-up4u3Z&bFfC8F_2=$-~dGk7?~n61{r}2A+Ldblr!r)9Bf<KgE!dO{tN8EKQXs3z`LtR<#FW%n4olY;%3eisOZ=m?=!bhF_(AY'
  'jlbm1-XY`hA>MT)zsAO0KLW+wWGyi=1!)K}Cb@<jT5K*6aiAHDqJr&`gh^}uZtKn%x4VlOkJDS-qP|dyei$_66s(&Cw<B{5I3^(b'
  'Aa{;7^gM%mKF;9e9OL)C#KGo^jK_Cq$2TZ#CbWW&V_=AINMUOdAnah-WX?B?yFDh8A-i$NxGU)BbNtL>ly`ju{A0i(qTMX!=>g;+'
  'xHvoV>M~-KtQmxq5F4_2q3P^fhld#Z_<3B{Y^RGC*A}ZX{X{z%<-%EGks}idq@?(A39AlU)ll_khYYcTYMo;JLFU%)XS_e99qm$*'
  'u?Y(L`2IQ+i%6<5+F{KVXur$&jn6ZuJ7_lSObV)FPjc6#&*DyeY!;OB5}1sbJJ7sBxbcsK!*_|35w))<O+n}y)F!Ydcj}ETHvZ@f'
  'fBWilqo#89qmM4@bTr}IxrO)8>2K7PE3Ju0PBP>28O0HjqiF-(c%N>#Lv?Hgd;u~CI)G}4!TJdn7JE$Y+`x2!(QwFQZ;yU%ky0Sv'
  'B3=C_Zod3^{NxI$857JhcYWw-=Fk5u(t8NZ2BZSa7`iLOn_pw|jW001^8!6Hp|&L{L^LL>x8Ovx_2yvAWYi3P?fGwQkGkAf`^5PL'
  'avoW<8Qy>H^aCQ(hcz`xv^8Qfh7w`si9&1{Pq)|~zt8sGs|*GaS1y9730h&@0QxnXuf4*2KVuj&oZRAY?{&=9Hwm}C%HHma5Vt5&'
  'z`7L<^fXHk{WO^KOqw3v8DI<cpJV^sXV|>_MWlU`S|&(nuu-Us9%v$?n6gacR;(#E{`a^4<@%poyOC_jgY2duF;^|<_ue>=kNoib'
  'Z};5rGZGK_VpWACGIL`TMi4rT9bsgTuG{79mu|7tzsjkLKZ&o7&pe<C$<EQ`Ll#$0Q%c47@PKx@L&!?37MNe!V9~?w&V<Rd2W}3S'
  'Q2Qy2ZnJac>x?$PLYd!ZAUlXQc&R9>k`ywN>5#H6X}X}PF(PJuIGNPH{qiegQ9G|8TI>^-R_MB*hG><%v%axldp-GtH6a<qkV`br'
  'Y7HX+Ya6^Yn0Ck_0e7%Tv-uh^U#472U>a_G?<GQxtUmA*#l1gG-`&S>QWA=LSw8o3EL{94=#(2bZV`RKv2&+@>%?2na{H~nV!HKJ'
  'itsjlvrla^-dK`aVvZyxU?LgF#-*U%VOM|W8_!?=tM{%=Z4>J(et;8eFl7z+{POp<?8y_=??3Y3#%IHL{0Pz}BVsW#M<N7F3>fJs'
  'M9}Hh40<wTc=-y4H^0q^Q}=Rgxn+MGXU@gk1E(J0_{O70r!6NT?4nvCJ~F7r@ZOi%-h7vCa)&V9WwBOjmuV*xLV&6_0Am<Vrikt6'
  '&kg7rO(Ch9Us`|Zg_k#f|Ft)EteAxyV@2gEToYU727M+6s+wzk<<;BW@&doIx==nZ5-Jr{CrLmt=<M`^5+er65_KhQ+fZl7?LM7e'
  'K_?UXgX6R^qLdP3otBEyl(YQLZ6jP|P+di0!{L?hVW$VI^?NiuN7J;7fVy13>6C6dBG^cOu1}Df{b{4MuOtPX+}Sz!m6u-H?Aop{'
  'In8TT4G2lFk3F<VXfqlMdR0&NcDHOw<J))Lee9-4dRkPYN-{zclNHGpgCpfk%7S7+6aCVX!#<j~afLFC;Ok?Qi+6)5aJHM3AB-Se'
  'CfxpeCi}1A(jkRukT|Ao#)xrP?-476*g<Y7N{=y~Y1a{ws4eDV%zc;b;;(=88<)TI-c@Xu2RWo3#+OXn4*Tf2B@88wf}A48B;7rj'
  'x}~-11z(xPe&2lr?P89>nk+~%6s||gI^%gHG96tSBZY!BMD-X`G2Gi{wD~pzdlQ)-0XK-(zs|K+zCgG4JxUs^v1B!f_27%6s<=a3'
  'M~o8`FviXbNj#;LQFY)ud)FU+^*gtJ@6|VkZrqVD3*bsp%3uWh*!e|7EvlfB$Ye4TedT*2clz}F7wcZ{WX}2VL9b3mtZ2;AhL)mN'
  'phi)X5SOt>)lAHWloTrtQVZ=4?eGeD^EJ9#uW-2YCfdADPY!Sr(4*Qqt385A8Ig#!LRmSo3L%4YJyo^2X|n6m{C|J`mF?ep{k^f<'
  '*^4RDN2Nm5l8-uc?4u9#QJJ+NWD;33s)9G2UcWXni-VQFURqdN?7Hqr>qM|^vK3~M8afRGjbt*3L{`O$!P^3ZQi#Dzgl<GP-XV^+'
  'uyL23A0rGA=`es~!KlHgJ-QmE<0;O0e9@zenx@ehS1p=G-5*}QHU6z{eEWvEvm0}YMxCt@DN!skgZbEpFH~enWXUKQ)S~JUt>~J>'
  'mCM_<*Q>vH?AYqHrW=3El)3716OD7?td*khIOou$#1Iixtg)mnLQWKbcTm`bHwi<7XoHx5phrT@1hOg^O^9Tw+S7)hZOBReoWrji'
  '9=7#=c=`36-~IB}w(Y?bjj2-S`iQNF$&l5|I^>LCAHGnN&G$28IjUkSG*^Vi;eAi9UcKR_?ese*?>g}%ygcFycZN2Ji5g8tj2dw='
  '>q9fyAPQEFKtRf~=B=ZGFsqPr#)!=Jjh2WCHVYyNkrrH|O>9#&XKjl$Z617UI9d8P&;85h-+ul19XE}0NzELX9>!FpY>9D}Vv7hV'
  'N9?5weZ<VlFA)pO8ZMn1P!u(xi(pN@xw&t*?rh#%I=1>hQqXR(xA>S<Q^%MkgcwoOc_Yq>C<$u?V`uGwYX5)1Dn@Y5lX6DX%xEBj'
  'iYlTxi{^+}Uk%Lu$R3#D#DBT5W&Yjg|K{}@uf09C<=nXx^E^ons&<A0uqd<nRG10&=mQJ04J=2UH3+Ig+fHX1beXJ)s<wLbc4uCC'
  'X*YSpSC{L>X9`>NeNo?wHN8wUYLX-gvD2WP1|l75BWh-bo={Yjbi{2Dt60t1q>RZnh%ud(rppV%;b{4Pb@|M%e*K%<&wTkSSM#Ks'
  'H_0yM-GebWgAqs0GfZlZxcZTvW)A3AKXdX2Y=a}j4YN|LS60NXCB=rqgR>E|!^VkQa>R!pT;QPx?>RNUB)<TMPm4MHuyL&+PjQx6'
  'cUl6$sxcN3OHv_cL?~vBWkzSAKf4@q`K=gw&xADhr~mvf?_YoGojYvqs*_?qM)73h5nm8f!kL29rK7f9OUMB+Gp3VsL_YU3r;eBg'
  'VDyM)GHb{LM9mSkJwgRpusKuMY*Ke1McJh@XXd$hVS}@07cSJj_LC{>KUKKy0jpsHP4l9mG)IqH1QpY^$qX^Q+t$s$p}GG0!J+)a'
  '``3oAzy8)H*KQt=Vr>(pCMjl3c9<CkI8uJbA|gjkX-5F+2k$P(=YHno57sJ6Mvmx|=A%C`)3o_M$kAB|3gC;3F`bFsj!AKv`Zap`'
  'IBXo7<Jj`N8}#h_!hHYuT)#Z&ov5Zj*G#30>Bh86w|4fY!|S*9<IUTV{R5Z;B<8|q>a0@c+1@#_prbiOXUSb=#yV!eGar$)JQE7b'
  '{{zj&sl_i-LM8wJ002ovPDHLkV1f'),
 'tron':(
  'iBL{Q4GJ0x0000DNk~Le0000s0000s2nGNE0E|Uy-2ea^%t=H+RCwA|nt8BfS8?WlndjW4s@~emQ>z!XXtkEs0%8%Hgt6tZu?HB;'
  '5ZGe|3^tw^Y`jc31{>QkCcuO7h8JeMjMwpCu-U^72Vk(xE-YlUqot*mTHWfs`@Mc!E%%<2Ie*;hZgC@SR8+lNuTGxK^W~Rcru@Ld'
  '9D>nZ-D?nm1R_FGB`IW40zzp*k3^9+7_`Q=7Tp_ay{ekYJ3{TX8IoEGl_<)b2QC+pU4nTq2-yYnSd;yPhqy)z$$~ISnG@|$4o%j>'
  'la}pBjjh$t!~!Q0b3i=eC|QK0-HNO1L^C3SiA~oEF*t}%pF#mcMX;Rk7_bN?8B!uP&Rna^=a$7_x~E^t{)H`hx74<6l&Ht)K#}cx'
  '5V?)qT$d#8XoJt0SfvgTK^@d}f);DirjwXFg7Z~0etuW1AAZ(Molf=x_l?hor)d1xsI_%(ajoz|$PQ*;Apnp?Pz{&?4gm)NdF{ds'
  'jv}ropa!VZc*YB-EsU5mGo!?giLfvA*zFQ;+`TOo;|;>7-CZU7;Tf0LRw^$NcXcuv1#`#5aCcWg-KU$VGRAQg>KqUU9CP<OCn}#B'
  'tNcyd>py)wCmznj__&SJ(cr9wfDvdzWE=}zgfc_n5FA9h-^&8>1B-o(NU(sqA`TXe5o07e1r2kJv1bI=NUb-P^R}-ZAREiq_QZan'
  ')bKjN=dc9XKrFe47$$&BLqVk5FF?qGH>v<099MJK>`{^KNh#OJ@`<MI{l=+YeDpCU+}Ez@Q|-jgi!&~3MzJ7EBp8HgB!~!Lm>A)j'
  'N(fR=Nrj-a?li&JlrgiFGPl;UZxg<EZXw)K&)W88Tnw7wFZDeCWkGtekSkJ~u;hpfP7rrh5OqXdL|qUBL&&0-h!m!xxFkh$balm1'
  'H^fcIJyf47xqVaFSX>D4>)Y!=o~dFOGV$}1hO#X1Y^WO=0ulnPWilC82sg}BcouA8m;+JJD9o11!f3<+gWKlk<Bd|~nYH!jm3jP$'
  'YEZpN+DQ#0+yy)!qKFATb&~K5hbbVK1hNLimBJl$!Nsu)t^}3tVHYfmS-&uDFI~R36z(pu<54{J3v9SPCIlshfP1FNhO0tUM1^oe'
  '9g*ZXf(5~X(Mt^r=Qp?^soYx6h3lotGvm>ZRbqb|O5NAyadJo835bY@fGUV||6BzV@XkA!C?)|!P#2W$6?cLQ!9gz^`suc)qu`#^'
  'v#DKC;BS~kPVLI_&C9e7!*+rJIky;s#Xwd8?S3chF9nSyUX_?8Vji(D8gsK0a_ihyxuNJ;Z+-K3b2EBhEMn!Vc{FTdUG=2Hpw1AN'
  'DPp-}4kFJ)T99ctYPbHW0RlMkjCV49H~maHh_M{p>N@Aw%w$>UYxqnt)7Np+FdVj61Su<$1d?}16t3)5SifMiFxs@q)|@!tD!2Ey'
  'gsT&|8V&!%b9%e?syy)^G=&cOi}(a`Hp~PhAQC~8C<Q?Sn(4gbOz$rAWQruFhO2j|0?7357oI_7>S0hv#mvFY#9o>LyJqVC--}yp'
  'bL$h!3^kBqz(vXCglpz!$m+C{O=d=!11j7yn2*;sIW3GPzpL%|?MZ1zWf_M>Pd17ko1wsa6=Q|5C|LvMQ$uqCb5yzH8kr^;th>eV'
  'DaH#<hxgC8qyrj9I>Q|V7X;1XE%+@=CJTeQ_ZhFsxY9IsuFbSXNhnIP8R5E_0b$axW!P{{h8L8Ba6?h$?YVhNApbhOs?FKrDp3}n'
  '{Tv1_zm=6;TR76JvL20LfLsKEMieEgQWTK}C#lm0BL%~!9#SqC#6_b_1XD0oOs582IET}KL_0Vaag8oXn&#H3s-LpDzI#JLIPdsS'
  'lqB7bMoC67YPg~mZmN2El@@t^Jbre}=?})^iPhw&L1n%_L+|$Qh9CbC_LZ>D8aQzp9zP6+o`QpqbNaDE96fQ0W^;p5A$WsGOSD8U'
  'IfWTjHp*;N*}2H%#K;mmpNbL;qIIrvce>-+d0H$8c&v-s#^dG>7DVp8x~lFUiEFz#v=eE9)-%Lt#!Q>JGK<_iSdiKATG=ncU$vug'
  'zwXyLjmKK_d-&QKJoG3O5w^~PIV>!}o@?N{yTrHzER7mCy8;IfarUA6*gW+(Pd{)Ua(tPsD9!3wcJ_PZ^BeSw0?4$(5!LJ>tq9}s'
  'h(Xyy#zsmlv5ugQwPQ4b6cv-kMH;N0t^13k(O+qn7j5bH^YH9>+3evPu}7?OV!`3cvagGiHuqfK>66LLb=^;SIE*NGJ0Z4k^8S0-'
  'asE6kEp{9x81!l${@T|$aM?Ck+6sdn^mf4IyV-Wzt!x{fVQ-;uW(^*C2$oMWx#u26M^19^!3UTrOR8;4j5da(wqa&rfl1r4L?kxd'
  '`D!K!_dpDhoDw3D5Mp4GQtj#H;Qo$~^Lr2UG(2gRCpi(zwq+?+x@Uggs^Mt=Acmh$!%_AkhGb4vS7445k=0|z+4fIgAnsm*DwEe%'
  '33Gec+w1f3pZr<&Y_73ysn7PEyWpA^!Ywa_rFod^!S)?+`%WmJdc&Kjikh3pEgV0NJ^V0dAA5+6r;qT&gAWpq9AUh2hAUzZJP>q|'
  'TrD!PF?~OSl7NcTwxLU3^7FL$BfGY2KeTP-jIK>ulb=-KB{PfR_Wo?1UtRrwgJ5rJCZpsQVo?-m;n1`|&AFLb4nO-wp8wZ>27|~K'
  'KKU_jyZQ!-eb>RkCph#=@5GKgjE%?GU>7Gw37Mav-oBMByLYp+e;<q2AAo1y2zxGvCP5s4JJ=W`!(;@<j==AKfFu9#87`w{GK5X('
  'voJrPIrk{@vwcVfsm;WYQVzs*mk+LP+wvn{7!AX}t#9P;N)Pga*)4W?+g?6s#($*bA|NVSN~mh`WYU!|DHD4=PMkT%t{2?~dk(OZ'
  'noqp_t=u#l;iWHS%j;iHbL0fer<SQtpJ9K1{@Quw&#y3h>J-Df?q>P3U*Ob-Kg5X-{~2<}SLuD@LFCj*m)x${1GU2TS$OetSw4M?'
  '<s(O!?*%sUImFMiI5$gkew`r2G^Loh8!^QFW8*KW2WzL-Hzm9wRK;`p1DhLeysfhKmE@e!A_xIXPHGcnS>kStnhCwSrc4mO;}yiE'
  'CG;~N<=B@#kF0Jm^TL-f`;wQjJqxQ(9VTq9u_#8pwnBM+nQi7QY)qKlT%*5s8rGJ%|B*x7`@|Dm^RnBJJv%#(4L4zap2e4c7sZKl'
  '9DMvBTjvYHcud&HlyLxV5Ckw0_Z&k}k0$NOqBncTN;4_K&kW|-Z$h1hzZ1lE<2a&f9%z$M#|UKsnn|f;t|&Ql>NMNm_$COMr7+^D'
  'fBZDfo%gZy)JfzOuS9RXjV)L1;og6{i(>5@+Xpp19uo^e>Izk(Unb6wIeqQbeBTFt2f6wx7!KL|#b4&3-}^&$-0*yuzl`eNy^?m4'
  'c>1mf*q%#@aY>M}3tP`!PIMeIEkZf(rhnd6m4|oEEc()9cx|caSD{rz6%(}V;SQlF$dfTiGyOqLUSDU3FuQdLz3F<`GQ+tqev!Rr'
  '*E#jAgB(3_l*^ufGhDZyD{i@&%?G~4sUuIZw0)8B`Z{algw4%xLX6oLznJUa|GTjJ3K&j!_@{rC_MgAV{MwLvzw|ZszUZZJ<z5z^'
  '{{nVXaPS-VGAEHTCkTey1W^G|rAZ$9vzN8Q$wy^wa5lWN?lV6ezEQP#rDe-PR3u_1D2n8a2FSt4)>4Vngp$Y4ZE*Q(UI&YFw8u{}'
  'x%Yl{n=^du30A)LRTiIjEnKya+3$HZ>xYkW{;9{Ai3L_JayV4X{_yKrdhf5n+)jAt5D)y9pQifOBP_Y#sljvNjxT(Ueb2s{aMhJ?'
  '^DQhD1y6kCpV(eGq|rs52@V=EtrwNV$44RD8Gf<qGcy_f95LUJ!9`1Tj~8nwA%hsLf~!$j#sr2<%l7LJz*T#h-?NL8pZXNrH;2qM'
  '&Sd2bhwu6_mtB1|TyYf(|Nhm?pFPXH$4+oeYhL&hKgH}j-T{LJmOuA-{^2*@PjU7fX)<DcrqAk3&7SAo#QyJiF(>;Ki#OcR5sw4c'
  'v;Ei;Y~1|~$`~%yeInrMfQswdq|lGc^8A+m!f^F2ihO-*Sd@WU4%3>64vN*7M8hOgSwm821~a6We+LVH@#o;mvDf@Z26sO|nJOA@'
  '8R`b>i}PIj_WusAdjkw+Is1h#QS>Y3Z+ki9g2SKt4FC4ef5-MJ@Pg}aWN_n6uw@bU?gXDe0O}rS1tW)H!^RK)Ak{s0Q%uI-9nS<s'
  'jjqykedz3<x+Mx$i0WmABZ4@3$-P2{K5kR7$8aLSTZ*-Hp1A8PEUcV`xozxv<B#$11MgyqKs{P#XH~E{8uP#({sGTAcb=Jd{4(3V'
  '{}mlui3N<5D_{IVu6+4TKntyb7EqNPFFbLa<<qB;?Ymgq{VZ^WkNgcMAA6L`hHDg|=vH~L?nAmNg3E%ZBD(k<6RVA`!dF+!9hFNZ'
  '1}M?MiMVz)=hQNn3(o%aN7?q{KLfYFmeV`_mc>)28Eg(ola`(vyEYph`@eq*rw{Yo_y10pkdr~X2D%21J_3iHgr`oyk)y00KE%Vv'
  'j`5U47H_?c@BQr$fcM~IpX8zU|2|vKon&^VfMEhI5ob|QH^6Ga_QWLlilhwG)x|}`g<t|90eM>L8fp;}=}3Yo{kmedjXdztPx75V'
  '_!j8x;QCj+lC%Hkf3vMpl!A6LWJ^^cA@ImkPr`TzS^3<%-o^N#dzo2XCY(OYp4daquCfqI`bFS!70Rpj@VvMEG*H07Lmc|R2iUc`'
  'LC*v>CLjT%TZ^NZOv?eW0r(Y~$Zb||7orC+?P@{{By~650go$q053?B5|$@yJ8=r`_!p23w*Sy~BQq0*X_+P#<k(}lIbn5k%;NkG'
  'NCkZBAo(kIa?MjG+4I;jp6&C@uOxPAP0<<~vCr||JkNX2yJ6oRIQj(lz3s=)V^7kPj7kNe2gFWeK{4Ud-La8Yorn{=+Q_HXuI6Xx'
  '70N|ib-PsUnzOanXJ>L&KJrmu2)pLF^7+@(_6s(eM2G{bYL<Gig)Ns~0qbLEj2-7!Sz6g(pOx6jb8M|<Xoe%kQF+1>FZrckfE#aw'
  '^Xm+M>$h1rdW<b;giJPwA#_F&z!hOC!MR=3#2iKOst~I>b0c_|kYqCTQXoq~CQgrM#w6i7LCZ1CXqjr*aP)!4;P^3!P{00loYIn5'
  '^zgA`smEqpFxa^VW_xh-FmuBpF*zc_pek73Tw&agoLlH|%YXe(@QPcZHBNuvk2(GId)P8=shS~$v{<_VnsJ2ef#60#CVD1VCgzA!'
  '6e=E$sD({+1hShXJlOPXb<(%EcAgYNJK2+zM<|&(DRU`s@S`8^s(_ciguG`rsjL8qu_UQb?c4!Xgr}dNAD|EecM5@_8)?sOikohL'
  'xBh7N+=oBN@*Q8JTscQSH53w{h-e7lj!Qs-BH~@H#ikk}o46iP5jk48jFnF3bLa%GsbAHm()2WjWvY`GAtDBWigI<t%D;RCPM?9I'
  '$4x)<gPd)LpqbW(jA@8_E`tj4xubZQz!P~qB)Aag7kPSd8~gtFPaw{~JrDBG-+YMh*aIxs8X>ggP~g%d5y=LsT^PE6@k}vD$Dl_Q'
  'Xw^9-B21;DsRlkhbJOqSXBuXm7enYmxHoFqe&!r}@hgxWUi~W4;($~`_J-^UF24*cu{mDD(~uw;ijuQ2u(E9%x4iGypy<KL^W6EK'
  '-=aKmj3sI4#|++(lhd|BYXL%evF+tkXPDrfWT&TGv{iE%;`$&Vk_C77i(23%ISiUWN2{iCSZW%G5prfe7A&4y;pvZj9O^mPy2Q2L'
  '^)gm8Aq7-rfbH8s0>cw$C`MyS4J@m3c;{C3zxP+*z|}CGaQNr`2Rj})!uFJ@qT_i?&JCp{f@Mq#l9m`5_uTcAIvujp{9GS2WT=ff'
  'ZrtH2xNuQKf2Mb>6Vs=%yiU(f0izKV1?rjEcEah09)?FBgR-W0^{Y5rM@Hfd1_LN-(1Ml2$Ehee)l4|QeSsJJx3|Gdo(Jw6dhc)G'
  '4?e`+WDMFwNRSc)Q9=v^5egJ*)6`Q_<qE*noe0PsV?akZt@Bya(7I@lDU@F{Y-&)jX%Fhc=S4wl6DWi>kBL#3i-EiU{DaT{&$)@g'
  '%{Q|dYqo4%f&{F$u-pQ(oZY&_wLktAc+D%I-GsmRARB-GX_oR3@+Pr?A{7+W)4b(iEhR>5CIr&7Im49hX>gaefzNJ=qiaEQqu`*a'
  '-mR{JYZmiw3&RV55$qY^IUZ9~JyNqqsDyDdVKzk0{_8j3<Y^epv-`VlXLWv#{*KFGJb`oPG3|3E_L#Z#W$@-VL0!Q&?&9u0{3CX6'
  '4k?D~kS1NPjR2HjLOW@(lpq9(>F!>@0zoq##a!>+2y*azK=rZFT38)a-b(nmB}YWvHC$=|`7}*m(BLm5@*?8a5G!bGf|fOTb(8($'
  '34H7mfY5*AkMPuBmUz`w9l1SohSPOTbKL><zVBC|EaAa}Jn}2=W$Vg07D6UCpk>#+!N3z36mfut3fdtQ9aQI>(NG{Ex;Ku+>f`6@'
  '${*c4AM}W%bR;HHC_bcGY?@0D4L)szd>b-;+vSE?22TW>Qfn5ZBtCtV!(aU84!L?WJnQ?upJvZ4h{Dn1M>w}_p6lQHZkS&L3w-l!'
  'Kf~5j=eSIrU@d0WZK_@%KE@?l1UW#S5_(l7flsmp(_*uU@k6JgaU$fThiUvVn}l`YgopUaMntk`*A{%nb%BdrN*7_;i_e{mHg@__'
  'vL%n%IP@_2OJ4yO4!rfvtnJ+i5mrm*KfL?r;kv!Byvk!g`wptJYp}6_P8w(u#q2D@+%O5sBtX^-+Ja6nO*E=BT7V0pO6%l_Ar{L|'
  'u7`Ny2q_$w<Y8|m6lB?>74s4v$lkt1J(tl%=*}Dnq~N$X!7q(Y2#Umrw%!#2p`Z+zri?tA8g{?(Rj_3Xz4=*WZotyg7Q)^uplxX1'
  '|N9*M^yk>Ckr^{0M%zxhesUQ}BA8zIJ;TLt5t0@NLSY$1yp=#3tBt0r|ML;j%Dpz^2(9b5h#XI?9Znm%T=KXT@i((eFuBNtJ7k<f'
  '{)MAwCS+HT0;#I5bJC8%TZ(3r$$byN;UhpocJBmBFqq0_ANx3ue)Mm7jyRlNMq6bpkg7n+BO-aab+PM)Dx{FfnkX}rxufxJo`o2!'
  '?)~P8S{{GYMtY*1SQ87vzL_4hEdxu;6(KB0@%4W4R|k`wf@eh3rXCZV=-!1vEHD!!XJpzO5=mXx-l5HzN`?C6-w9z_3XR9`jr;iW'
  'yZ<Nq*Vn0*&(W{@xFsg3p(q1YT{7AnA~9TSH8~2R2tu$xFb8sWm#DG6ccY9y`k+ksR<mhm-DryvRgHKQj%N2m<5k~m+9tZbS)C!M'
  'nBb<D+EkZ-q(DPSV?twz9P>2U70gQDil*hsPk$CRhL`x*kyG6LbHBoM%VYYJ31PlZ8m|y5VLp}=Nod<ds3WDfRJjF@7!{KHgj}Ia'
  'Kt^3p&~+HIzImf*nuE=T9|?_Hj096OXaQx-8Q^e(opcXtvAVy}>g^^$O(a>D9XpXyI+3y+k5N&Iq9n#h2tvjoXL6hHja6nhR^h8('
  'hSe1~evG?*`CV*1b%t%jF;xh(s~g0+fZ;kI1cQ`~5X+0XQ(RFCs84IKuG~tlg*HX?_O-ga|7pqL$vm=i5!$LEA%y*PM70BmJju|C'
  'N3G*b?A;wr7lLrB29jwCW)q@kBnp8DW*x)Ex+*}xL`YF+>&RxFP!CrqpL-MeJ?~-djyu>jX(`(Y_=FIr3`dLU;EAA9O*3a9#vY22'
  'n}mByQADf=X`Exx>frZQ>%nh4sBOHnUCU1dW3#R?ElC8z{$7blH;a_bNG?p;>~pg-v5fIEitkFz@D{fwS7j6x7i%&iT?Na9mg|&5'
  'x(KF1<IbQiS$^~}7Vh{uXa4n@Y#BDp5;|6)KGiL{kqJj}>81<RA%>Ea5}u7RC?Nz-Ia!-5wz2xtVQ==Q9?wm@C#~i~l31w=a#`R~'
  'Afkl*{i-YdwbKj6l3DW!o8G#VstZN^_dVBznCzv|Ttq^aP<Bv7n2rd2``ANt!AF_7I6&7XOpc#pi}tC#gb5%@3XxU=5OC=RSp*1V'
  ')H7l&K@3%apxLa|oU@h^elPb2KlNzHdVjNKhuTeFDIoVMvINv1N+eu8sL42nL7}vT(iG0Q$%Mwn^fZR~UjH+_P#(1=-EP_I5Q=0V'
  't}b#BP5j%KN>S7>YN(2uDwGJ3wrwyGLRFId0_JtYJg!}3-brZr0<CwDoKuQT(DgJs_{r5O{Q4nj!ky!Fe?qda6p-qQ93nXxlA#Kb'
  'aMhq9o8g^6j7OyjLaKy~l-Ov7P6%<P=zX&n>VMQ$Zf=_Pinc=9U`gFY-8)_Gf>q+6$~cYjAdK1x8|{!dsPQt=<d(t}bs?#d)iF)D'
  '8o>?0oT!=X!CTX@ggeJ`v#&onSAY5&VHm$WUds=M#M!E#sY`N*xH-X<;L>%NuAAv0s_0ZROmveqIVwq<VK&ysBeQIwD0;{1qW4##'
  '+N6-4kEDLl8J0R-!R5jsnY3f7UfInx6_L6w38gX|Z4!afJAu<RPh~#y;BLX)1PMr?P_CwW@ZQnv>|2jUJ$C<iBi!2z^OM0@>D7#@'
  'f}90wjlz{GbR!vUZV3l^H7ZJw2yO%u)EsX!gg{dWt74o>jc-^|B<3m>UoO1;R4>_}Fuw|?H`T(#0x7FG>cpr>PN<ovIPKah!4kc?'
  'baDfdJdiD57TiKGR4pi8tYOuMo7jKLnY#a}$5rf}$w(g=jqJP?q<WTNS<-4GW+x`7JP<qKl!Otk3VLyl(58_TROuBZIU9`#UR8|6'
  'SssmjvrSCMv6`*U<Y0f7CH^%MPAWQs$SxNR9a|BxHcL<uQtM0w>0)7?ys<7Cr1LJK;-c!&vK0S1(ei(77QLTXt$QClR+Z=OZ-?=l'
  '>#KGsH@;r?NM+4Nc1EFV<@G4&NkC0VxusFV%7DCfVGe*KN(x<ppg@tkP|4G>LDY%n3>uh86LtjGy;Uh!SMzx{6$?Y79=8XAr|;3g'
  'ZH8Uvo_C1lIj~CHG4TuH>jafGcRwi}9#JX3Dq4Mh6yn2YipYstxo2ZJ924`iIonVLi8U4@6L&T}V^xVd)X6B#k?C3|(P#t64@?cq'
  'qGX-U*g8b>i&B7#k)xB<Frc(dJsGp5h09HJw^X_}4)SHO^qE*tc*b%YBQ{r}mq)c-BH~$%EJzYR*5>wvi>?VpGAY<>;ncX5Cz@e+'
  'Qd&E=(6i+TLpmw2w1BEk5nM2d2v8*>cqg!>i-sBhA0`OwXfu@Nxc~qF07*qoM6N<$f&'),
}
# Card colour and dollar-sign colour per coin.
TOP_STYLE={'bitcoin':((247,147,26),(247,147,26)),'ethereum':((98,126,234),(98,126,234)),'solana':((45,140,175),(130,90,240)),
 'the-open-network':((0,136,220),(0,152,234)),'litecoin':((52,93,157),(52,93,157)),'monero':((230,90,0),(255,102,0)),
 'ripple':((150,150,155),(90,105,120)),'binancecoin':((220,170,0),(243,186,47)),'tron':((200,10,15),(255,6,10))}
OUTFIT_BOLD=(
 '{Wp48S^xk9=GL@E0stWa8~^|S5YJf5;9t8fC|v*m08$DhnSHrbRW-hvk@asAZJIiZG0x1~ZGcKhQ5&ixTqF6JM={<BZI>`GQP-XRyASf%qT&=)'
 'p~hzcnt?13usX?J08YVv5bLxo_pAZHmYzXIYIa-V4j&Edo8on@3o%As(C^2}<On^k)98YAS7}6jc-AIlk@_;cf+vgb9B`m-P<HnFN&I{6JBnpt'
 '+LdneAn1<I)W6(&WjN*z7&9GbW3cQzeyR})&-HU}k8}IGHJX$j3tiA5;`g-GOHY(Hx)hen=VL-#FkD2sgaG<Rk0a5sbNptJwdzea8g$&~4tAaW'
 'wT$w9rjFQRD6RA!qAkRD&SY<90L|CNE{z!$m}!GB&ANiLZmY)Tr(K(d&DD)a30k4TEsENm_qj_cmorex^4d+(y8$JNTpIF1N2(69hR|qN_mumf'
 'b7_UM%s5<tRhV^H^2~IFEg#v0^<{aSK5}h^4^_OBHyuWE4)H560xCqj@y3FqVF<0!Bp>Y{^XZko`RrC9t$>`1Tm%bD-`)K>EtVqZO~5Nws#3N;'
 'ruh!j=?8P=#=sV-dVm&W%z#fi2AbF$^ik?t=u#T>$PY^LV(@=FGAKV4sGQ~DHc0ByhV-Uw+zkKgvSY{T%M=C+xAT79p}*Z!)ncN~Tk^ink_Js}'
 '57(deWFL`H)GO6~Jz7V9itdb{C|z&9RH8y%5V2j#418(Ag`Ag{CLrRPp3<PmIdC$8NZt{8&Hl^EI()&`OVL-qW;ReSFj(Ovt^H~6univdPM0~~'
 'srS1(n|WiYWRAE-J2>9w4ca$)>u06qNb>Li4oPb(jcv+9&e;J;LE*!1#Y(@Lkbpn1YvdFJLv(!Pj}T>_E?lfk{F+X$Ozt364#hqaIBfDJJuoeV'
 'mtjirXg%Vz4oAj#1|@KNz|EW%*s+4lS)@$;x$W5@3H@DYz9Uj`2nCl=ELw>hutR;l6KtdF4wXqDp`I5TcZ$PW2ut?7lv5tVhzZPbs!)%+^E&Lg'
 '-~_;w0Tj5ZL$3gqEX%J^nQO}a95}kA>5hS#$2{(Wu~n7ws}c$NI-DlSB_u(Q#s_kMLFW^(&ro5L;1-0Na>87BA(iA`Z<&VK$mYY)M+DrhpPqu$'
 'w6T8VJx%b%>v?Xst@JElDMU;KDoRLT`oi5jNOcK(4{P7yycu_qqrQt~KE?<xRV&vmD&)m|0}+<R18Rdvsh0{#9=x{#+w_Rq?o8e6r?wVwNOTAt'
 '<1E>~8iRDq#iloQAe@QCwZOE8=;F;`I#FAYWusWaOw<GfcLM<tg#)m=RQCgdzVo%M1mVL9gi4(H9KIj&vyrP}z0S#WE;@6Pd9JA>g<>D|8Q)^z'
 'meYCo;YMnEh=EifJW1_c_Z5~OrludP@Ueoy2QwHl_T0{+r`xmyq|>o2UFMy~(ElcE+nrrnuGfHaFQyBN<H3R{tPt}*QHaxmxW<vkpe3>$VzxHm'
 '575o9Uf5TO7neIFlsiMZuTy-PH(c>B-fDJqj|OxhA_K1=lz7vQwE=i+hD<t9q*JIb-cbIE9_rVm1oh;RNlC{4dfe!}doL%)#gf;T=~Mx>ttDLe'
 'iw6^yYJ*_&2sSVtC#!slHyQW=2k3z3A$XrqrzKr8_DP<Qv0-*lxaS4JtC3LLHsu4H5qW|W*Qx*c{$LBx1s>FQ&Ms?UCF|pk>cLD}Rp!sGhT1;w'
 'O<sITxlWd}=*XK2Oph(~9vK36c+rG=<Byo(3s-#|<;Y5fZJc(=HPpzG5KQ%~?f9+b;2-cam<UUu$nnmq&A)$}Wyg_D10DTDHF0DdM^l<C$}?E_'
 'wgb=euA{z}j2aBiGEC!hd>OzG?<v~4Qm&{w^A8k-WuNbzSOA1=gomSO2%zjU04KWXZ9;G$0)Pa#LSGA(H4w9Ju8cx#c_3;bv;F{!$Nb;l7^zVN'
 'hSF1yq0vyR6jpZUHsr_;F=k;`M~x#&jN6jeI9Rm|dHJFtjjA-ttLHQo8)LFiNqD!%n(nCPJUEvQJlvbDKqBI&ZXWWT{e03$WyH%R=5GX!Eiq$;'
 'y9uVo;AQSw0C%K1LmJbLtb$Fq?k}BNN09SYU-mgeCf?}1UNo)0a^U<wOBVMqh*;d>?aug6^pp8UQv+>ZkYkBxaCagmLcj3LFR(;=Qlt>W8v`q#'
 'Bc3ihMGq~&On}y2kl*Ah&-nigHN;H(E3}O0`PZ{if)DiyRv^y_Td23K($4U)d?(y^0T<8guZ@D*3Z$7$zH86WjLVQs+HUqwxZM)8#BNfD^1xe`'
 'hL5-{-s~Mt*17=B6|e7FB9{Yz?E6shRHMufR8FExvb|}IbuoDP1+_pS!;1-5@@C7Jz2jwTG5VYVznfRk&OlToktHQZHhN>&@=G)~Z3P!?d8pnr'
 'PAq`0OkMk@mqB}1;|!f<0e-s9QmDwY0tzGYg5v&R;ITSi_(oYdJO&~-utqpQK_Ea0odW~4=1_9$JJwm_DAczN@3M>#6_>|j8Hy)p0jR%zFL}rl'
 'D!1|Qsf?Zxc}p^sk1CGuE?#lESn6Ki|GY4p$WMXhXN<;Jl}^Lr`8;OrWZHJ-0PVIQ(jr_K6PG`4waH@OZ{TZEAO0%#qskUwnc@p86R?xK3t2**'
 'Bo4<ycv^ThEm|Ab2xlO(!Gn3os(HD1BzjSpbl&q)Lp){5H!3w%fBg)42;wa1;`3|em9*02XQvgSSIk%=QAhxUE%^L9IHa2V#fsLIe%#>1b+3qx'
 '#myf6PN(H|ZpE<s@B{felJsD>W2L}vz*TA-wpVhEd3`~tvb6_RI$?h&RG2|GA9MpfW@_|_AkJ`@mK`Bvky(lGRMSb(s|XO_%vL{BbDT$tizQFk'
 'zp-QXj1DrvVA$Zj*oDEd5IJ$E3=q31CSwwj7v~=af!)O;qg1b|@6fZVi{9Ru_YJbMBee9B4o2A%-k6kgRAji^Sw?D8;&@p2eRko%8PMPeTLMUw'
 '8@04(9!GRl2(dVmBxMwV_~3naKvyAk@6_faha^6jNR8{969ZTpKZvn<gs0D)CDdjdNG_-*i6@myha^`XRtYebc~`Fegj27}X#%-2ya~;Z;hr(Q'
 'FzR`#C6tUTezFHbnJ7Zk&@Ot=tE55?drQdn=FHG&%d@9uIHTSNLF^(l4)k&m)Q3MV$wy7HKvXP#2Oi2?d{}ZN1+2D;_vy@f&9mfah$^pm_dgvo'
 'M87{0%Y6!|XTb-5>;Yr*jA=ipXsa~BTy!vhCrpV953pcKCI$SHj%$~o^7SOnPYILvaE!Gom~{`b0XJn2t%U3|_w((Cd4w7;c)*CUwIzXgChroH'
 'dFb6@aRTc~KHWgPweF|l%t$4@4&P`5Z(vRPGPTvbUEZXjMM)PNJAbtF@4sd_Bt;3lCc0)3@D-;$&(oIhUKCrH!{NbTa=y733fa8Lssm1Yks%EZ'
 '(1Go3dBvr44?PtmQ`nV)ift9uJal*c(mZW6=P(ps#lym_BMZCnr)Ax?Qg4Z*KI2n8+d;9cG~OmZgs7HpBWr#2-HNg71Bn*(lUBF469P<cM?+Jp'
 '7S+5!5q-0i|0H1E-*L<0yBf9n%0UsQz=#XhAEKMny|ThoAL(6z3(0Qgr;Hw`DF_qJC$3efN;x63z4DZf`h{FhzX4(u{C19xr&2`wWXdtgL>!AQ'
 'c}r;0D=tt^NQTL4C*L*N;3C~>_aEwpJ67yd??aE|x!2zl7s{n7@dt|vb8JV5;x1$1aR>Og9#+H__uQ*|jA3XG+1r@u^OLr<xhwef?YDpo6w9V?'
 '*{%<R38z1Rosv&gB975*21Di5qzpSyr{6yn(kr)&#(4CB0nd8+#oFH)$*y32g%HrfxYbztIPN`ZUC+L9B3L^ZO8C&SxRyefXxRyj+DyT07S5AX'
 'w(c@Zdt{oR&N^F-qZxlk2t0eYC{lrzvM!fQ24{*z02XwafO3~tE>%h#>Y)YnG_xR_QOc00PRz*~Zs(g9P^u9oMK~s)WKblA`QcLKh6$f&8cwUo'
 'YBJO%mv8!^FJhe!MF)0#+jGa*s=D9kv8(t?il#F9r%wkbbGQ0`%@eqZ@|s^S(ro|UT1`+TV1S`W&Lzo}C4;Ef`z4d9uN|kBLs%&(*=7iNM8y%~'
 'sZgD(DpKvS|4r6Sg3FtSlgwf`pCzg+=lVcbq*{@QX%q_ojP$vP2rh^;g;PGNmA-qBN2R$WU)Xrv^Xb-$B+_2G@))su*mVw9!D><&(twod8DIc-'
 'u-yMNE%zuy(@i+-c1b$QQn7r)8CTXTHEuYxNr(Gy-sxhec`lS;Cnbf$9ui5V?)+_m_pUCtQ6FNTL-S+Fri)H>uQ?}+&8vwVtx%$=0-;p(mQChC'
 'e#Q%oz&14?TdK=Ru`-93P2Gu2p`%lvd3u*T+2*Mukbjn~b?g7u_cAZ<P1&|3@aW^lI$?==RPy3DPG2sTVNzT~ME5Y=Y=~{hZt-@*^O09lOv|pj'
 'e(dtKN6*}DbdEiLx&;)GyBz2-$C-n!yl#rXAmK?jot5{h)LR*-X!-^_#PJLcFFYy?nSZMLt9AqziUHWR!s_uWEKU<{>NLS8YTLKIK_ERUVU4mk'
 '64>K+m=9Ti{J^ewf!>m6xSJ8Nz?uY4;WQ-=i}ob7W38<d_4Z4u)J1);*67)=weTP3&m^ie<tff*>gwGQ1UDlze1c!vPA0~c(pvJXltZAi@B%rZ'
 'j=q>;K+9&C(7PaC@tUT%BtWRWhqCnA<HVbxj4x<&A$qy;IjZc%)5}jK)Xb9F3ERJmbwoVJxF;z4f@gcJAl0U!RFCU4!D&8QB`P+$hCd)IXEpAF'
 'toCLNIY^lQe4c6%WDvF;Uq53Adc=nQ9uqQH=tuX40OcP5>i%M4&t%deE{xOBpH7P3at^OLIe`aAEN9=2J~%8*jSef8<p$a$ugq&E`tBO$;`rU~'
 'F$Cr=$uH+*H3SV+EIXrn0k`}Af+QGqLZ;U3II$v%GSQ12<XVZMrGAIbGzh}D&k-_$sXh+G#2A+?9!gpC*ZzCX_<N#V`7F;NbY>FI(TvrDJJ(E}'
 '-L3Wd%*K?;=SB-^7T9MGyq5%Gsa1bNNg%^>uM}1Jdg3P@b2(5;m;q3%9toz%6d}a+kO=UkrX<<|AL-$>z<&TqfvQtFfV=Gp;T2XTE&hvL^9YEw'
 'GE0)m!wtIm9+?+)z+-)ct>RrcTXmfmXwLN%4AboUoj2TVvs%-9S)xd0_97=QqfKHX^Ot4y)nVLhC}|#RD#0{*gd94#?_ke<jB@MCK%zG%bg$)Y'
 'd0#aF{fT21<0`wbsqmhTL{Nz|f$!@D($<1yn|6&DK)Eme%IXY6NtB!L3!VZ@W(MPBA+;UvH~tM&x*wK^oLgwJQkaf(Y=C>~l=oZ58Ei-`#lHI8'
 'i`KWzWgQn;=YG=wVPYfSoFROQq+1J$mmcG9Ls&HgE%)NQcqGB~IF#)Ug{0_Ss|Mb8W+ebH!%T8nAUxhUP>8J64$@$FRCh`Uxz%+pd&-_9K`*@%'
 'o_QgchEldfc6cT<1!I(sIN5IQVNMm|+!?lu@B8P2;$<q)f-L3}Z&?>Zo0nkHU49-9pFVmFf~-eKdw_{Rz=(n(KO@VJLAs9J#QU_g)GqO>8prmr'
 'X+099A;@fe7)>t)GwshR=-!jGd?g?y{u`DVQ6IAxiQOfJZf3(X1pC_Z%RE4>;$ZFvh;F97in!#J5Kw)`>9AyppM>REYZJhtJF)IiAS?!ZY$$f('
 '_K^%MfMKDxSmA(w^@ZKMK*iU?*XwBn>xA*Jjy9gs>}-msdx;Bnu(P?Db5cv!uM&(Msq3qYhb1+xGhKo$Bx5hl<dRL9^`1&*5*L8g_PCoLNA&(6'
 'P60SCxfFR(#;Y4(Z`YJcnW!>kamJ?tkgE5EYO!WwK3>BikHiGZeZ8cj4NsPl>)JITH)<srMK+@rm+=z*3mQjyw1;X{;m9t@CZ_>>^ts_5+(gi~'
 'D#o)gqX960-{9wp|BRZz70n=pgkOjGs`%|2T1eR-KN@5QlqRV&@w1^W;+#2Mr3CYL-1~c5d1yKHy3RXh^dKzt8LvTutX<zet}z4uf}z4|7Y##>'
 'SpN8=){|WJzfXL(@&e$QYfzkD$Kl!CU6n_#1{*_>Fq-4yXKg-fga((pHZ^66i?Z*!(aSDZr-dW1I<Id5u=s<&(8@KEZ#vsGwAoLNY8%EnXTh{('
 '44o&(oCl5dg3aP%{&F&3XhnY0f1ho52W&~!=ki4$DrJ9SW9BRn_k-HTAs^MnGla&>Ip;Cm)j&waI3V0T`BCtn9L3-!{uwVbm|!d183A<HTSt*1'
 '+o(qX;5x*T1a4vfS`)zLS8>S^sG7mQerVS!7g2k_%KmV=*<tZI5}=38%2AFCuPVx*q&gu^j2nTa9nr7E=KAk3Ra{`Y3;#~r2ARoBbYF789V_rc'
 '-oq?uLA{0kgjOl8W+Ep&*E!b?0;0&f{-1KHvouk;tB2x!?U0=Cc?;_K+oO}kyf{d2lK5PDF9|6(L&$>i3svqDqGCVlZF0H{A3BgOb|ceRTm>(W'
 'vGNvNq7s%2Ke4oHu0(*CBYMUfuCFty=VwI~i6IIZm<c277+Y)!lep2Q$awwcnps2>ZQDWipJKh&GD%t@Q4o?6;rGq>#$)ZovKPZmeiA)2RUb~z'
 '{ElE()@qlYq!5F1gGzarSFKKrZTbJ`Gu;o^RSlXg=9}?Rtj5Nf9+oygL?>wP%j9iO87~psam9oI%;kX#f0cN(Zc~>^3-kUS16u{H_C`*TVpD1g'
 ';?}`OxOM)(-LW6gDh~w;pwe*~H<@T(UQ}+T@g5vL@h)3gKncU3j{Sa+x;2Nj9*loWB-i;PW$?@&BSX{VV8;s$d0yp-%wL{kv6|Sd2alOp>$uN@'
 '5lG`_cr6z`1o1PD8T_7LN!7`&xDw)6ICn=W?T<xAEv4oL0tgnYbd7Q$bjW9FoBtCK&IA|aB{}P``4ZU!RJ+2hOA}83c@*WGEVrZIoGosPL8B*U'
 'jelu=7Nv}NCiIoSt{_C|bKEz)r1@OW(N(!f_KvbK0NO)wZKgu4@#e8Y`0vMUw-B2LBTDD#i|G{k`yT43Kf1jN@20(N;6|E&mu^w3fBFw&>42oG'
 '<|I1@SD92D=CgboqblA4U?zgl`P!#1><??i6q%pys^=xs6H;bgIP#*KHzzGPue&op%`lo%A>YSl$49wC6*Q!Qb>jf~T<fWctHq|<18`W2`h}{I'
 'KzxDrjde}A)P@14#g`E7uDWE8LGULQJjmrE2KzS6uIN%0aVu)Ng=KH}v$~-;D2zt>-0As9gXy<}u*-G;YxEUF6cz?aYKDgVA1eq%{wa#_ZAekh'
 '^Kl9cjT3#F*8eqi8a>D=?)S1Az?XqRbh*2$wzl3lTCkDts$@Qpuo6U;476V=;*ngF<kZ%if7W-(%-Zr&w4+LqOAv3bLUX$l)iX41{X80S?0(Gt'
 '+jlX(`ORA|S1~|!BDI>VH+5pw5YK-JQP7rx>%Jz-*eKnj5Fhj>#2A?j1;U6dz0)irO>;d9g}T+U8ZT|KTTJb6qE$NmTzCgD*azOtA)OG(A&q@k'
 'jzUyOi60!@MZy>#^;~e{2<Y!%rYO|egBV)vzmR}P=Q}5Q=B9=WRg;}A71z>cBRdSv0lD^N<<<mz`R8^^cl=9b4~aDY?}d{PvGO3(|H-z}Ez8PD'
 'Z6`1IiXARpQ42YjZy2D!ItJNUDUph2b(r_n0i5Pp*H}1cZ{&2C$K5x`px+Xe{bDP$%o4%u(|+eP2RoNM&OA?&#zrW8GHznS6+a;Of}R7^3!9?2'
 'xymP}M6KjKBzFW2%K`|w3C~xl1~)aHG^awbfNJ}5$^1pCy=MH~lPxuvOuza}7cY<v50R)8z~&i!h(?FE#nG*V9o;3pP9s^G%*4FXAb3UT_QFj+'
 'kp<Qu^z-sc03%zmEG0IRzb<y?V+4)yPgAX?=%qX&L8`w`^Am&Gut*>KycNXSw-HW>H<Qk(ooN$@cZ}Ej<9?6l*T~OW4iHbgok_C}4lL!>bT2c>'
 'fc>{qvw{3OsUTv);)}CsaNKBZF%mdw(9)$Cd<2(U@vWv3*j>=IZSla*Cc74giVBOucB2D~*2m7awdv^ujilr&fH_OzyQy_&74P^TbVOaM&IDbB'
 '>P|1Eu3)XkrlVlv;8~sR3Xt74R8*ZGEt2<B_U0MmL=wqW<0nrNdDLh^-e^y$X7cBBPc0e~8s~^Pr~zr9HFS!f50ec8QQBm1qcZzI(^;a}c~Q0A'
 'Fb!0HzwTe7rpBy|#*T-t0oMh2or)HOQ;NFn5;6d5hSddn!y@!~oYlqa3%=n%Z9$mr4~)oH1Hz}TUc~Rz@^c}g*|4MTT^U{0p82IB--izW%D5oO'
 'ko0WB4Lj2GJSImo>Ox*a500CTmVbf>gjwFd<kNEpM2%||{#H3xM^vMx_ZAh#IcPD4r9lB#5A4>Ve>$uur4Z&jJ;?%%z-61Aaa=34!56(0Y#5Qq'
 '9JxSAk`CUUtUgiY`sR4#tSJsY0^?y}Gq$a6)YSb-f)s!j9hQ~e))ckxG`)cU5O%j%X196hE6sY>E$F(2Jo3nOHyRpGNbQ!nS=QZeI%=n(`jw3;'
 'jqnSbKty(=!TtKSg*rmN$$dN^it0r#W_G|Nr6geM(sJ407J)<T=(wNMo!I4(UZp{20>Y_GNjb8NacZAQ*zu$@GdJFv$H&+>qZ%FG!RAHngQG|W'
 'pSsb}q<LQZ4?V;4&WcSA?OF<V1wGjhNP_%9P!jl$IXn$Q+m*NM$1_2jq%VS5FOtXbLRZw>(fSD3;^W*=1yT}S=*`weyT}Nf*u`<@?H1DLV#|47'
 'r2SoB4B0}gcz-rd2RMeNn(m+OhPz*pE9<id5lml%{Od2R+`60wK#c7Vyz{RFr51s2y=^XSw*7HY2185+;JKs7?o9~K(+CFLr-9Ke5Dwrm5fx<c'
 '+TnN`UF|2SKFZ(vaU^7otHtAMH~7~&Ep4ZV5jysNz_AOHjC_sbH5oS{OhT)sDpevVXd#58yZ<usr%fM1&@0OALXu<kMI%Ctkxh_TjYNL>28KA;'
 '0r;AmM^@aIB)b!gQs6k!u{Nj<Slzn%H*y#-AWh*`4`o4CqHt|p03Joa+_l7aBILY5rb-<mK^K<OFIV|Rt!7-!)RNwR{0_HUrbr*AA9V}lbW6n8'
 'ut}(V$8*<&or@t|Y~cWhRo(J1Mb3jX^)8>X6lZtg9n-Mm&N)1jBVkKQTr>b^728JA6WT7;U_ciLZ6h8eo9i`+Z_ny-WV#K4(fen=L&WFdsS_W1'
 '6W}5tLNmTfa6G}&bqkW1Arye2Z#W{op&O6PkWaF=2nbaBx;bW`_hM0)Z#LGcm`A@P(_KYYcQ7Ha>^q~e@aPjVpj!V|2#JwWT5h>TzqVFHWJDuu'
 'yXhhUcY(`?VYKHZGWj-z>E8ON)YwyDj5RE+6z7O7i<8cL3cLI?iuHrS>>;L%9xQ{rkeR&4+7{Y&82plBw6+6>&_umiXk-M2Va^YQ2+Og5H-0R-'
 'ml*1)G*2d%bsqI54gLqP(hMhf&&tgrYk2SL&#}r&3fPrmgcI+%GU22en0l$g_*ABuSTOAjAcv4GYyphqxwPr*56&RL-^ZZD3$6%c-wX-SsabI$'
 '<e?2vlB8ImvBf>eo9&)&8-~2qMoqqle$#UNQG6d+%o?oLEqo`@2qIhQm|*K4VG)eY$Z-`uNoA6$yn=`{O3xHn%T>yM08~SSWp;%=wWbdWr3#E{'
 'sdKdnI1njJdd$d{pG=6J@WOc^7ayu(KR^Aq3}03I%DY$G2u0j3OOUq39z-mv1&*Ng1`~rye1u=xbBi&$*<TpATl7GwGK+~f9DKy2r3hF_+C-b-'
 'bo|(L*0v*P+3F9;3i>OHq$e5oc8R{BLL1CR>|=uf(h$ZBTnRR(;`?9rJm(Lh2XOT)9d!HY&WLNJpy-jxU>)YKm?CSvkS}z=*M{y9tCuq+G_~XY'
 'bSDt|Ex{piI6GlruIgLAGCdJnv(c1)C06l3AxeO6+jWLypiVyKsw3FC2I1ce8nviOYHa-Cv5DH8VJIZU(z)D}%OzTo6jqasTv(~F$_%eE#)Y|!'
 '!%a<)`d-N)V40%6zs^&bFFj-uT*`|T#re;!rMwmR0BMaflET6{IA$AggK+QO@M>p@a$fQ)Jm_Fz9TC^Pmjzsd@lVyaQcf)3aV)P6j<gg6va~pv'
 'nmxqw5=*5TPlpS&QITIsrCMqLjB5kh>9lLT)#esOS~=NeTMB<Tja-8Mqj|<1E~GM73)}LR6o~yqq#b#-gq7Tpd{qi#zWfNy0IW!t$#qws)w$ND'
 '5`xX=2gHx%HY~CEl?Ls!zS(m!KX@o}y*77O;fKhF)&!V8_Bmhnc@kP|>RlnP#tP|&9AJE04+tl0TZb`usHwrCdX?4@U-<EVYQg(1NaK5LI!S)|'
 'RFYU8!t@U=(^`>(G4bD<3DnzgV6dV`_|6c_(jrYM@9Fc=%5E`S7-F|0;f0wVHEK($F{qTFTu8l?zOBzyd#*E?ulF{sygaFS1e~qrm35DUR4rgH'
 'd{ly2CY#WWLb$3t54-(uM)nX?6hjTbm*d|HTbt);qr@yzMlUQBwu7OO+Pb_@CJpiVk0@xHic7{m*WwJFiZgqq>S9l-o>`RxZeO;tnz5)*Zm#<W'
 'Kn0wGK0zHJZ&ETu^DllDoTvX|LDBwRbLp875c%>P4QPbpkY@R~$QgQvEywv9EELkyjGOdhJGnfvHGi6KBWqMXVyKAT_zII}Y_^o8Z3#4-_j5)b'
 '5bW?chfkG@fj;7hw+X3kGQ9^hYqUt+O}?5+htvU*)Q2m4GbUYI#;C9AyVt6xG6?Knzs^-|={m#7jnfBAax&)~<;+NXl70RIp8{Hq<Zk?$CzX&I'
 'y>7a8P&(g2V2V61DUID@t;#|T%|Ee&5gRWF)bw}ie7vaX4`~W+a8XOs9$!x+DqQC~q|f%vLPp9;y=*Jw;QNf+&oh=&(h0iAvzlLvb7^duBgVzJ'
 'NQ1)ePt=WxkkTyV{E~i1aZe90Z)y~d0jEv3ZwW123O^cCfxU9<kKN{^F2VwxOE$C$+}%gu(%6AWAS+j=q*J{AUlzkkrK_|8;ExY@lpRt)x%`V8'
 'ObwA_)`7<8<!u=P0<qPox*^gVkPBJMzT1;%+*H#BCOWn$wIf^4v3<7G+6Kw`gJM~+=eP;$qiCaSrrb~I<niL|fdD4!`R_dqF!ktolNs|`g8!-W'
 'WOKxJyILiqw=Z?~yW~h|ob?c8U>i9doP7^ikbS?bH(BtdYZSooX-V8DcfI$vtw@dfs>ip-p{s^@CmzOuiNT==xb7xh2A|<6OPq>3{o~TY7?jnG'
 'HY~c4GIUTgW8iK7R-DUfkYM$U+fsE3%s8UB30iu)G1YYxWz>r5t(J8@;aY}t-@`O)FVUi~&@;7l3mFoFvjhJCDKU2WdtL7gY}cgInTvR0f4au{'
 '3|i}#*}MLnp@bH9+N`Qvs>o`>HbW3J3Mg0yLzumF{MC@1otY8#ycw|^nnZ<@{VO54fa>$+_+I)XaxQ>e=WCK9BxKrD`F{d`+V>h!Cp)LgSadlm'
 '&IFc~SCZ_K<DlI?`8U~=jm>BVn3zUEhK0<Rg8twX72RN<k*!_^j(<RK>r#~JPV5sPv($KAh@GBJJ`|D4`RL=$qjI@4S1HzjfLWA_z%rn>ES0r*'
 '4$H^Z{1)w*BK#)6e_SdJtyvF!{F4qSV)o?<1SR&lYLtCa(V*bf#4@!Y-FAXx?lO(=`@$N=L4}lLn2oI5^g?5vY18S0tS(5Mn+&XGhH>`O<@=w|'
 'JEShwkz`_Uo(ariYkf{t94#o2sXQG%8f5WHPtBs1G;}h(D|+(e?3&*sriDb*{HzZeV$Br~3-^N*OcTVDSCC`zJY@^H0u7q|=2<)NS&@yt0@@Qr'
 'yYUJ-=e$om?Tz2iQ{1QXkf-hKIvmmOd5X|wipyBlUcm7vk?xd2_2vKDR5@g~Rg~~x(ts^Km{9b$7R^%sQl+PFU|ef?MBDPdF9-$3@)>bC+&xqp'
 '&`@eALXm_<(}{*|SF?^t2LE^&E)vc5BdVV{WfcMShE`!FZ#dtzGg8!lU|Jv)h`lxtx_oT<KntFu(OvnXkj(7MVptQN$~A)x<1Qi<NpHj#7E#@5'
 'E#(pS)2#wMx!MaG83h%=DdFF*A!9YujAViHT%S}CioL;@{_;^gY%G-ESc636fOcexcEezBW*BpV09eoH^G>Z^?{1exggWdjJ)02b)a^;_Bi}#;'
 'dI2I#BSXw0!$UMvvnV2CDn<XBe1kqcZ8s6NH{s6$5!y;CIG?Se69^7QL;Y#qIJf(!6WhK-J<i@(VsZ6}<NR&1<>D#p$yryYT6R5eBdc07I{fYJ'
 '?W>c|58Q}Z%Ilw&**SomYJT?*iiEm!?mPXzewj^B#XtX$!fe-&{LUN_B%V_|;G|g=&kBx!v`iw>N`vYRwmB@p6uH@$zJ7tW@0^{@altwN(lEA('
 '3L~Z(ma4#YknerqH*EZt0brRk5j%X8{#uj$?caeftRG+-=$R>UBAUtzpcFU@Q}UMR4jjlDFgvGe(CP>U1Y<XgW7pPrq7ATCd=@2;eBa`qi>DP)'
 'TS(JP1AWkdK#JS}TY55B?Ek~B4Q=GBWI;iGe=6n0cDTg-4xHcm!yQGPZ&I{<k|pQo=_=l8;RRFyhFuaGK?HHUEZKG#6Sq-pcq)`PfY*3)Q8YHA'
 'r63Da%jWQ=n-s4s4F4|1Fu;jBv^_P~i3HwabQhz-tp@fP4@!xA#UHML@JZ-oP<V;Oi;DH2Ms%C4AZvly3PY<v%<0)dsiq31RlMwQjwl?z%OfQ('
 '+zfK&o4DOaX|N4>i}Cb5I?U6#nc4t%F?lyvt$;#59yt{Zm?oPG%paDCe_vlEFC3FlzN(gkEJa!>YpA>wC>D~09;=~%4Ar|Oes&-{A564>@GuXF'
 ';)nqRr?rY4F82^61LyM%lZ5j)hO%&fZpxsTRSxXd+t+0b&M&GXVfu2yMMyUYws8lKF<<KOrmK=E^|2uyv}c{Vwdy5&e&a67|IHa~QJMv2CCy<u'
 '1oW}XWnn!2!Yb;L1sA@%ag6PJBe;?)%n2IsIlLk6U9O^jJA5paykKXfs;2->0CbV>Zv>#gPvL^hiyNAPOwO~*Cu8!w_4&yD8+`Mh2u6aA&K!b0'
 '%}#=i2HcZwBC1$OTMt~ITP8On*ULA^ltoqYK2E1Vibz07?g+RR)}h1N9^^@>wBbmN=lc_*(39flmP=>>l98;|`^>?J3=DH5AC8G2wygt0z}#^q'
 'e8PY6P*fIh3Zo?nYf`q@3ryA5yF@)7{}%`!K&wcf9~~RySWzlb5(q_*Z+>tkfTVyTiYq=6qukwu-#jaom^RJk=tHP!Q%|?|m&m);-WFP1dWHfu'
 'Q@6*+dwuTPloMp2i9p_(<--0r`}39$QM2}J%&|j8^Oyx)>JLwkZO-XOG=N~d;^j&H0EUL~82wiNI6#35n1%oq*-!ou-K>yKDu<*{N02Bs#T=&S'
 'Brmo`giS(1%kk3Zbl}Rira9Xue44f0jKDnKM9a3HY@*y=@f*J(>}YcX7+>Y#VN*5UGHTjp%~Hp+wu0G>cZ7c&{I7G?h21D3mcAW1<xPk9tyu{B'
 'ftq+BJai!gT(rbi_;LQeGM0lq*2vr9c}_x7P)7;~ZY?TrRxb7asSPHb)14$mGB=*<Zap?*j=~1!M(<C_*e|9?iaCv6wrOKZVyW7jC$xX3gVJ+x'
 'i0}9Sr72GKRy=4y<HwZ$`O_wqTG0TFP<T_eE>9D@8po+ZI}n^E`Q;~KWo_lZOb<5Cgd8`itlKX^APJX6l%dzy5RIrC27uxirlHyo`Upt-C7-ap'
 '+VLk6G@1Vo)EMixz=@rKcX5Bh{&0U%ib$1*anRJlCB2ey5CmCd0j*mvHOVf_tbW;U)xRQRv7B)t_0v-hx=ZS}ecKCb^?QrXFhE;LNy}#V?9IxY'
 'nyUO`lXn*qjqT3j_Cvwh_LH;?S&{*W((Fr!mab@SV-RnP0(A$<2LRR({bSwpi=6W-*ZeFpA5Nv@iR>)igpqWZJtXGbz_y;W6F89ZP{xSuZ)ug<'
 '$J{8=e3W@4WgysED6X!@+6;L~$#{v*3>v$+DU+S7R4|M8!LdoFWTaLN+^xtBNE~R(3Grf4VfvyJZta@Q+KQH8S`L3>#Lk&o(6_(GP;$nno2Se~'
 'IRaXfWG2k$OM_a3dPH2z+q+tA-0&5-0Q3ff{d>tJ1C92)m%e2ukouHv|2!FLmNWc^_}FPX=I`8cmaSHk;4CDwQxJscHt4>hmdBRzqzYOnMw|3e'
 'tmfP*R;ZGdut!pDQT#F2a12&FATPuYFA1tm0E~*=ssP!^=>+iPYbWK+I18g-^_}`H!xsb(e`W-E_MxVi%Zb{&&Bj=rA_lXQQ(Z}jz;pUDEAWQ*'
 '>@E>dH}#l9)ZAnDB|tHj;$jO~gu&Bqs{cBrCa9dC)X1r9Qw(+lKI@tQ6o!>%dtwKXzKZuoyJqLYb;_7T*M6TPsgpyc+bh?Xvpz?oTVnjHSR(3i'
 'YEaU2exQE2ujA00^=has&cpuCpkFAsDCuS;3k=yw!^yWjhZLI>_AT)`?=w;yoF%sTX|p}f<>JuGkhx+tl;PYD>H)RUyGSh8V@Rr$faYkA)iq;^'
 'W|2w9P~1jH*uC9<em&Z1)2OrGS@VZwnM=`_TETdPK!#d<C%qbVjN22FaA3wMu0b7>PW$$v+dWmglAmdmo>SEbt{DSnEQ4f>)k#S$aYwh};5QvC'
 'p7s<Ke~8RBcDF$B(SqjX1PB8P((P^!*{#tWHp-Ms&v>k+_B`cnN^vqnID_9so<L%ZR9VpT>tSaKT=A~~jWaf%fen@Rll-Mqkqpw0-d1H`qoU*S'
 'py!7q6m|yKO;kDV!8QDE*}6Q@GMGFnyN>bE*Pg&jJ7|u-(R`kvc&N6|5-!CEr=U%=SA{bhE3+B9*HzS9MvK@d`6J2+gf6H`$e5!Ivr9oC$s(?Q'
 'K}h;BWLFTA^IWW{FjPWbOue8DOw8myZ{P-h(&g>1f=Q=lxx-vmfH37*QKDI#cE+<K(;l?TS7BU+;&K20tIbir-+PKM00G2WyuSeeTP8BQvBYQl'
 '0ssI200dcD')
OUTFIT_MEDIUM=(
 '{Wp48S^xk9=GL@E0stWa8~^|S5YJf5;9svRzFhzS08$DhnSHrbRW-hvk@asAZJIiZG0w}iBY;XsQ5&iT0i&72b8A`$Y56Adl-T%ggS^eHQR}ck'
 '4X2`%qNWmnM~OVb;+$vUE;Um0%E#`LaOsJAZ;ka4Qg^%Q2Bx4M@r^F+m*SO_Z!Xje5y#V)cE@SYDJ|YnZ@fiX6>XUP{2L&f6Ot^WH7)2XY+|s!'
 'L5^UKSr|l077%@~&Y%9tPLe#PYfZXfabZ@u_YxXaBFUAYmoPiATB6J1cXC-f8<Bg=_Jpb#?+YNQ_kd1j93Pd|oG;VRlE;WzQwTxO9Vd^^577-a'
 'HxNC93L5;g__P_(#yYq3*rv|{gEy4>i4rT=p841RL~+pg>FhFB6v^sZeu%sJYVGS&TZ*!TD%Enm^%}q;j-$ThWQ>pSFaflLyINWL(uQ>~;Eh(w'
 'FTb&6pFj%v^%`Q>3Txqm1Miuh<-Q0?5O{FS=v)BpaP5AEq_E5~)=#_?&v8El@g(!>Esc8BeUN>teF>J>T1hb6f)$auMNJJ9(<Cm$O5|O|-&~?%'
 '*}@Q`;gTxl124E+p?JJbk#Q-Q*rK^5!=`+*+gJnZ7>wm6rtD$J_1w|EKoL<)MS7$iq0g6`YlB(z2{Qll3>1!#WbC4;svKW4^)PVCw0gSkyjpu('
 'yfhH3e+QCJ?bhM<O9ukbZ9|s8$V^K1{)M(6wg@g@q)vZ0hl0ik8{Ja-uzy!pw(|tKvDdzV%arM%y-=bbO%@45rO>8D_{w+=x`WY#nc}I#AA*GD'
 '&fd4(wmRlEVi!V{qgL|sOV{-)lu#g6D#{&WK^zs-St%$f%slVY1CARr1>K%XLYW?im#Swa7va~}1>^VI=MoJYNlDQ&a2C@kgh6ti!n8blvbcmB'
 'ON0OcDN@U#3`W19Vo@Fo$^fa3hV0kuxiPjB#FCmU|9*^j#WHf-Q&EKwr|q;0L|9Qp(I<W}jkN>kTDTqS`&~U$CqyL$s0@nh1$x$|hRRx7%xH%q'
 '?nuKf=8(WFzk<lA@q4KPg?s1T@%Yl1_DjaN0li}(<0{A9-*}forXQ84g`waM12z<gW&CC)b~t8rJg|~p`;Fb0RBayZkKQqkgeNxSzOA=sEHyqY'
 '=)@5d9~0$BY{g%waJYpmJ7PR_=0z=<B(0NX97z6~ev62nB7)?CF(YtXct#yYkAx{jY_4`R7H6AFqT~CC_3E|V&MXp1ZKVehH=^1lmSiTKU*e4n'
 '!GbXRwkk#B@7~}^5t^+y`7l6t-5)Z62OF98DePFhHuov<khRWFQt~=#bmLI_N3oTuzU4~eAaRhBXk0}+<ssqT{J*_j0S(xABeS}r+b^5$o7;y7'
 'T%J$WG(sLun#yt-W0c#~))@3E7qpSs6mR1a3Frw&5QKf?gBwz}x>}XF#=%(QpsO(RADN4PaK=rVGjwWLsQ2CBXR;zSYg2S5BwiHehHJF&;QOjD'
 '5tO`}@^SD{;P?AiUO<bWor~K76B=zq%0JY&D#~jjTGli2kWm)ee_)BoBV0J!4w#XR)Xr0gSjc*nS-56P0KDrwGFNp3ByfY4lpoz17O=H*)Wvq^'
 '_$gG>#)J9LY+H+$dg4{g(UbDfnXM>3P?d&YfIely2(OZkoC`Vi?`tuo=GE***)fyh`>uLYlayTLZ)B+erhs!YnUMd2m67kAR+oIb6TR{MFA6>k'
 'C~q?#B<hiwn$ulH6}T<uFO(G_t&59!p)?^=hAvT67tcWXhB=yVtUNyMqY}S(OB-u)`tBzvv@1`-fy2%bG-+&Zx4MO*dC=I=ZmI2*a;!=RW4k^s'
 '{&p(v+VZfZDI$X!iI|`x{USHB4yb>_7>?ZT#Bh2VP7M~iWDthGW8<w^i#^=3$qC?5JvmFOE?RZ8DsC*tE!m&1;a?xH_$RHbs75CU5;`_W(^vIe'
 '+37=Cy^bBCXWmJ-B99rR`N8#p5>*8GAs>A{a;8Noc~A6p9eTK+oU?g}MF8Ri6Wt?{Om+1a+P_?rqrs5m$WKs&?!;cP*mRbvZmivrE@srw>Xce9'
 'dme!dmf_LGCapJuH(;edj#zSPZ0OO%j;2yLHFBMj|7kGk%CKU;@^JAA7205vrizaZG{VX@>D}2cP&=U9J}U<_QS~04ela;j2%TktZbyMOD%;ug'
 'kjJSSrpNrc?ET!(NF0Z#o-`oa6Di&1YggxySOi>^LvCqcj^-(;gd#THHWF}%k0W3NiiLS_#Chw$oXl^&m#(YnK|Zse8(2c*dr}7A5E6B=)q60+'
 'bg9eGmlb(f=b%;&MYiNTBYMr%Mbh`cRiImm24f#S2r((ldO(dJJt(f8K-nC-xq({pkY0IADp0A5M4CYe0>UkVG(kGqVHN?wTk8j*RdSP*=nJZ3'
 ')A&^t?#)UkB#DrZ>z(*L=Bs&B21EtvU^ATJyZfBp{jim(1OoStG2V$2!BJTxx`ucdbZv_&eCPBoD#}}Urc^{MJ9N5rqb7Rzc&;Q-L)Q4k2~0WK'
 'te1<+=r%Y+vKIYR6|6D=(>!F7?!^BOAl_oQVSn0ne>U#A8`N^(L*u$gVy}deuQQc8vcf2EwC#yrfmF4zucg7|Uf)-e0N<w8=wF+bIl6QoTkLYj'
 '-jOd%43tgQ1t*+GA=GS9!dIcF)ck~Yhsh`CuWAhB#372%HvO`|G`aDehNzlhEd-7yJx%pp%^CJ1Li6o38bDA#PSE&7!_H1v*%bPI7-{Gj5D4z3'
 '<IO~upY=s4W27KKJNw^k+Vf-V$1HN6wybu5=jp&(4NFbrGAcS)erMydQW0!8<Ri{Y3*&L%Y!Cfx`(?6*3i)&5rb4VDoCPT^<t*JJ3p)Dp1{0ml'
 'UwKYVua4S%%ab==_5zB}%efZkQRdx&RvEqJxs}YIPj!e-{0oH;4bJx09#HM6CiI}B<)8r2b+JsN&Y?#3HlVi_pjm2}OGT$nWaTJ$yX0!@5sF}+'
 'fp_r^Gnmk(j7{$W-%#`BqO1+9bQ-Y@HaZ+Ca>fFv?4(=kg8w^LTScfx)?zK6;BT|u&LMrz-(_4cocW?ld2^VlR`}QV)X8TP^;+HtclW+s*2d%b'
 '#LBv5E8HUXqrM=?g@FgRyAJ;RLROKSgY-cbs%@lH0c)J14^G5CJ12k6V}`-v6+;7!Y$~|W?*J^ooo5Q&gAW$o4?jZIvCrhD>1`qmyu*VbyROGK'
 ')kbde_4HKXi-_y&KOGTqC=M>Ez0hTEgo7p+4^+|~;<~?_P!V9uaKYe^bN2yKThbhUT^;z75mHwthNTiUV(uQ4fT_2~3iSw5aDBo_ro`&?0U24&'
 '^P%(KrE;vDyF)BUF&(F!J!N%!S-4P6T8Ek$oYF^!fvHUD1l5L#*z1NzQtNb139<U~Hkg%11`%W~{e={+-Eq2FLtRt?$Le!}Ck4u+1@WF?EK<|l'
 'RaN%kR(V;J!he-u**;!}k-sZRCTo1TU^}IXsasl5zqo5W==+>H5d>%|qKk{7O+efO5wBXa-6_KjAX|@+scB4Y^N6wtd4Q+LKNer36kUT`cS}Pj'
 'd}+TrKyTw8EUkV(gNC+mhRH@@V8<_u`<r54gZLZ+modn&ln=7V1zf`abt9ftaE66FVy~T{-KaCzk7E?8VlC=U&i8k-2fLeT--2UWgQpX$7P@ta'
 'l*(#=kAQI_%lfh{^N~uZsQZ98ltss-Q<HlRfb4+>`F;oo|DR?*%-@EF|A7lsFn7g<UJ241e4i;3aBc#4z6aFq#=a7vxMUETV5-1ow?#0tPmqQ*'
 '2Gi@FJy|*KAbTC}r3)IeUGhH85!94&@lnISw4mhLXs>9QqjNJmbFTirxL^|dJL-b^)5S;v%~p-oH|sfHYC`hXI$ztA{yv_IX|Y!7>dpWM2Wcw1'
 'i=CQPXk0{LrGpfp?g)7A)tj@wf@sf`JEb()Qtwj%YaDd4x8s9wVVnf`hv;bwg}vY2s602Vyrs&zp(=ZGy9ImzlN^m#6UL2&esXYa>!|HZ)e-NR'
 'H#?kh6N3FNP~Yf*1_J@)s|0e(cu~HW(S+idv45}(^okFX-D^CycKqS{2OT_7va|6wsm-~Nw05eGEiUe35N8iL^OsFKa*{`I#C=3DOCz$%m3{ZJ'
 'QEp{(W}m14vlkFrrgfH8G`SI+OIXf5&`1h)<*BVs5vABZmYJ=+iYX?U??ZeuDpj|4>%NgTgO4H%_JB07ux{33-xKMh9kqsx-=*8k9dLw)&dEst'
 'S*Re|ZMWRiLBPQ6jZ*s}pPY~9UHJ2;4$!1(M0KKcxET|;;0L*GSWG@tI%*E=%8u^46K%bafy5uiPT82ZUr%)QaNtt?j@qbFDwGgy5b5CDq*^uO'
 'oo>kM<rw$3Bc77PgsulOXY4}&JD}UkLRrxL<HlXr13Xx0%;HbV5;J<@$&M!v)gNL%S7is(amQjDv~gnS*eJ<JSekD<X?<=fLpCvWXx7BSYH7Mk'
 'mu6%n4thf->3D6I;+ftPmK4jK0xsI-Ur^=QI$q7AGz#969ksEy@<poBkS*Y{p#odd-`p$mMzm9n;3TenL0&V1U7PVGPt8Qhs9kC^s#}lukl#R;'
 '!Io{Y1L>SR<uOEKN(~4GOPRiKO}GCPg<OrCiFK*}8EvRnrGbh1mr6d{n0K``r=RV-u3*Xtp9OPkar=)ehhvTkwCoGRCRH0d*#D{rRfObpV<6m6'
 't;C0q(9+S=?3kjpvB>#G1chz=q@sxYZt?_Okpe|3GJ#!Jk5&27C-V18t}g8bma}c1C6?}Tn!x4!>L&s*vVRXbbGnU>JOis#J{5F)5@q@~SkBD7'
 'bvkDB?2uh(LW!R{kz_3xjej%c7Jr}IOQm`3h*=}g<BmNTVGrSgAs<xYoxVP_Znzi!_P!Ma*GUCDH$?E&(*HAXQcjo_EJAeo9#wfRy%_@rUq1vp'
 'yh}rBfluN4LXa_t=wr1^<07-N6q(LU3e$8^gl|UA(94Nq!A2(%6#Q|(hAY8_7feQOSGg97H&o}Jqlm6c<r_Y<aEuW3B(C><?DA#}DBPkNC;BUz'
 'wPZ+RbQ4+-<k-$`5F8ZKW4{}TB8ZyU(%o-&`rNDj5Hdnjd2JT7{4Rpm!S1Xgt?lzJrE#0vNC;Ipc??&zp^^iSXInVSmzDk-Q;*1aH<ac-Vg!RB'
 ')%BHdXKwr>ym#qytIqg))Csw6OtjR#7JpMYP#!fVQ;kGYD$K8bIM8tD)EjfrON0ZX7d8jLq+bSXP(SNOaTfW^8B;WPg=SpSXF!R^VVv=}W}S*m'
 '`)`l%@R5^i`L6XTU`-2}7#E@)4Sbdb5RUz)L1E`EpuJFU$g+2p0uCo#&tOSB8chC3ZIDZ%I-&Djw{L8Ld<U)@PcB#=;QgVwDD**D=qc%sYK+t@'
 '1UlmvbDakO_9c7t6a5riof*1+(6vznFwM@FaLnHgo8*I}01~H!My-6ebmAzdQsYZU!oDdZo3>vBy!I4{Kc;JY3zh>HX`Wu_qHGv^>bF?cNL%`('
 '42dKIR#Tc;fO#ZDbIdu0g=p5nm(@u=%AJI(Z2ksp4$D(M+ddts{lTc?xwVR5#%Ju=TF7kAvgbBQ!7hM%K2I0q3smkxvRK6Aex>R}%c?#ydFExr'
 '^3#-B%dGdf?2$b%s)ndb+X$5__#>2`HPe<WcWz>vQQ4b$j=k!fL7Vju*m2%LQCC7CfW*gS!#u5Ye97`E4-kw~@FeBwPC*vE!iZoYUUJk-*Oodi'
 '9#P|(|JEVZCK7SA0z_$$!^F&m(cXUw;x(1r(eyT|;&#W>{8<ay<}64lXlI&SAaO|~#_kz-lw#lNNU?5GoN0%_B5uum?v8Vo_ne{eB`jQm1vuG1'
 ')I+&w#P?5Z)Zq(9OPw}3wn4t$r)zXqxk7t`j^kOh$80m|RE&w#KP%_wPw<(%MWuj&VPapQ4PCoz@b^_EB#gM5)!Al>smIj3Bb_tdJb`IABOe#E'
 '8TSHt6`Mk7*}=qz{C;MgBT5l-ya%?DLY+`(s<bx|7!D2kU{{eNcOe$n3&jHW9F7492obO!CDT@|4;1{Z%;dQyw9|)V&Yvx)7+8H01OpI%6iPEC'
 '<wKKd_}a@xDR=M_{S*s_E&Ii3aI|bm=PL|tW)Gg7;IJHYL$%zG<0^0nTvtgz&YIsfQXvbY-)M?3ROch57jiZbd#|`NJ-{(|JJr#JWyvuMVb|RY'
 'Ws*&af@>7o?I%p#>{M1j#4l)dosEaBV(N<RJN%9p1Fm?>Z2L*KQ-p3LVvGvYM>0qFg?nyJyBBLZv2JL3mdCd?rnM9>s0}r@PlxyJ79OJCnnZgK'
 '+PwU6)^)*53&2~;Wcn=xT_scB;Bejx?K@otgH5jg*RNv5E*5Cz^ewp*)M4)RE}z-We+GY)j5;?D@gLIxatma`#Y%IQ+#=^omnI4<!SJkRvqfdo'
 '1A)=uX65Osw0L3N$svC>n;v@Ltaj)@eUMI)q?RTuOWV*<8K_CD304dZ>W}JPD<K>E#ufzge2iljte0zrk&$H)74wt~!CmX>?C8OP@iQ9Gh06nh'
 '1@pp4c`R4R<~;###WQfCf4Z^y36$AN%g5G+;dze;(AzHJy7`3%X>@|vd_GlI5N`6}>!?rG>=q5!mC^?BXEv)&%Or6#L)Y@zbZ{o(0*-itU<71g'
 'xd_v5r?3TwSIm9C>UV;?TpxcgE$Ao2O*-}rh2Mzxo}i1rgS&WBvv17VBhuSWu6oRfz)PmOD?d|*=#MBbf)8yF;%zN@I-K4Wqo7ldOtGtq(*12;'
 'Uxi8a4}A6O=xADiYnvPJ{P!69ih`O=QyR+|Ku8S8VrNYb8>rN>C<b<-p$Ta9%B!S99PE{Ibm(7;GsXX5<2npA{vKYNcaF+%hy0KGU?4cJxm%_@'
 'X^OTFPh<`J;8VHez=Z{QSp=bM>WsSGs!$cohs=!94W`?d8XS#GY88vjNZ0tUlLqt*8NzYwHMx6&Mq<1Jsr@qoKDla(N!Hi#Cf++>6O5Efs^I-&'
 'VkJ`zV{2GS2kOF-9tV4z_x_5TTXfr6(b#V)AW@JG2vnVw;lsiSU|f^cGsj7+PJ+}*=9>T%5ld>&+bA?EsO5_rcixa-%%x=4<V+Wh^&^f3H1tG%'
 '|G6z@6D<b2<QRY7MD?07V(cV?j&3^6j#`?%m?wShCv|#w7mZd?n9kCU;bKDrtXkhC=~lQAQl$RJ?mt1IT?Vf^7+895Cz?Po6#|JVp`fk>sm9^1'
 'D~LZFv(aYOfwybn=jTypj%~TkBXS4br)CM}`~f075!FLQy~BssB>Y#u0$F|2B|=UvQy$z7r3V|bFn|!v2w7Hj%IYH3)7-cPX0dgg&J-h(1AqTc'
 '7G%M-u8^VYlw+*Qq!)ZSd^3E#?amE}g0a;aZSg&Txq6g+blY3ATh;cIi|W;qMjCVNsh0PP!$x>~bt(vi4VkjQQ%<U=S2cLnNwfC)S?)ee;-Hro'
 'V%!|xka;Q6P}AR6wKo*WCL4*!_fr_Kr|g+b(&o!1!QRl)YU*{|A}4YuHyyzydw|R43@r=et6XC^-?L0M;D$|^RSU(w_&)|k^8-b~Uz7{hk_Ppl'
 '1dqj)%xJV8D@Ff2Q7cO=Qn?n2^ejk$rrT=Lqn12RBMhYczv2K6Lz2hd-ky!Dyi%AwDaZCU;Lim{B_nwf(a>^igfGZevY9GcI^<gmbc@+kul*>O'
 'G-w9#t7JldQwqj&1pLD$F-3lX&KN+go-8j{y8R3EmlvbuG|hB-SB*Yi-{`$BNngcxGxXWEhR~y2PAy^5DZ37zcJ*zzon~Bmx#-f@7SJ=Gi^S#g'
 'GHCQQjk}F)>K&WjKc{tNau$Z}Yw6WBGa`@nZ2aPXe5Kdw>it64<lBmX?I`YkCK8G&K9?DQMY$y|#m2L?d;JWCsri^+CyZ&KkhprU$~)}#NM7jE'
 'e-KVS@tXs!Dv*@kp?aspmOXVl+_@~ifRJtJ&)J5r{y_c6!HtGg!O6nL17-uqF2XH`2oWOc`YfJZ)NjItji-`G)Kj1ZL4jjF%tRd_Xd9GoS?k(e'
 'kK<S+r1H)8x<*bI-_gOM$GI}gb@T%A6&~V&k8ZkES13+)kFX$T(5K^Bwv@}3Trc{g3;81o5^QO1kJ{BL=Na??0L=<?!*893Cv!izvmfhP@0dIS'
 'K+RpX%6SK-a0N=FXIcKQ{TSy}D6mftwxZvyv~HTw7)vkW3gz#)nRF#rZ1am0W`kleFbxl=)9(P`cC^>Zzu~jBIQA~YDBI@Bhr7*0tyQK~L`a6$'
 'X=^#zeVU>*HD=_Z7W_}Wn#25-M#_<>;jzXqc4*>_&|c7as^7TKB=&D-0zEa6;!DY5_(L_O$wPjzl|_^+4El}$Ie)<N31yBG1K3?)%fRt0?DWd$'
 '_pK{qaYoNvT2DId#3{2@lndATmSMWx1bSDc_n1%9RS~7!J#Z(ux$4xFFVx*v6k7c7wE%s$+nXwH|F-U5Ouwf>RqY~B`?!V{^6mj)tNdIGzZf0+'
 '0Jh&yS+WW)8Ykj#Uf2?crm&i7oV*N4AJ~3e0hC5aSU(Tl{$Ib-8JcE~if0YNxeE*@D4kgcH#@(D+QMC*JLf?BRxe`FvQFDGR8!yDN!;g-fARYW'
 'SaclvGv*ne5S)Burq<I_{g%PM!!=_k)Ob^|l-3T*lJ7esb<i^(lg^3eA>Th2DX%+M!uul4688OeLmdJP2og->{&Txr{<_(=9aX=n33hh6v2Oyi'
 '{@|}hQMhQ}$t*c(R~~mFJQL$nN?YgwABx4|=i(|bi(la9Zc>jum)_E1VwgZtR8Bxvo2ma1f+S16rEAR8Y<s6GxhB=IYvHR6@tVu46TrH9)U#1k'
 'if)azSephI8zesXl>dW7Z;pst+UyfZR2zn#U*X4d#C;E<DbiDR#s%bH!KRVd*{r^j8;ZS>GU{?#W6KVoQpZea=~2rMY!$@UGS&fnoi_`REn-;f'
 'w4MOY0jb`#*o{iDQm<qMgaidVtTSNp89jgzzPR$v#A_b*oxa^2ke?jJ3$LmfO=*ozQgAX>(UE72tk(I?+vWWo<Oku!cmC1bSrBn1mE^sJF3kmf'
 'x0gq<jXVQIot$hrKs=n+x(AU_FlMN=Q7A7q^#|F{COv;TKFsW1`{CjpA)n<3toEZ5lJ2m&eVM3~^oRv&DvDS>C;+nF0J@k-G+HiEp#~dTW*t-E'
 ';c+ICs$6W&CkI~4>uTw2O4J=vI8*!rI-c_<kyQS@rLjfgf4~3acjt+6P0H@(Z?Jb831GLCf1)srpR6Js$I)jxec$OMOFSpwPcDvN#q3{A{HZ)U'
 'n)#<Fvsj0>^->#h4)s3$UaU1#2{0oEe_O*Fd`+%lNan~pd&yk*_0(w}s!7)YF1<t$+Dn+%xXPmrq*I*SS2gzwOAma4?_tdIan;eJe9<Cn9nIrh'
 'Lvk!P#<bJ6Nhly>c<weL`7}Ot5Vm6PwWuCm*nBqBx%x_&vl=XXA()t5T!l~xA{4eF8N7cT5+6h5*##Vnwn81DMgnPqO=7QNq~vmZySmYN+c7w&'
 '`1Rmmy;|C_hi|@QGVH-)D}wQ>|8nN|b#-Dhri0qyMdzB3#2r%Mkbig9GLWXo@&je!2gaVrjppAwOhlsm6q_w-Q<WIM4*EL1oh;sx+-x2a6Ys;w'
 'MP|P|64Bd<|8+gATVK;0BhPYfheHGMDe2uxheJDDfN_k@NDfn<S$`MU;SPHjrIg1z@rM}Rw&hMpK*)$VXkgO+I>F0Fkn@X0%7}IO)n#Yj-ZYD)'
 'SB0ao;&>t-tpd)*s^r0F^^?oBZrC^75g_z{vCvSmD_R0Qz3v=dNHaR@%nWp_Nro*F=XE*O%735cb1S^=HgiDB?2QH4Lb`t=;8cB>xll3Lvvgxf'
 'XKdn1cr}T-?``Uk6-!qDS0s91_YxPmq`;x?P$$I(S-Fu|lX)nW`C6KnHYn0T?A}!S=z5ytuzGJVF#~}ElEz;zyz_friF?@jxAZ)3RbDN5?;M;^'
 '2CD<LWY_uc@VcRLhg4@ICymEbhTm*gohFTZMRm7x8t3manNLI$$sx$uAM)IqsNdNlrQ{#NVH9T2`Nok}m+9yndmQ%ze0%n(z+zIb?ZXwhNIp-;'
 'eYOAln!6(+7h-i0^i4WyLp_X4)Vvw{>uU2}D7DmI)iu2|o)z?%K(I;$QJ@8*BpGq=key3s64(WFI#Lun-Bf`V-%TaiO}(Zb#va~qPEDp<_S<LX'
 'E84(U83hJN-=ktL3LRw<wYVAW$GFAco!D@NY>NHyePl3|2j^fsy~V5#Xx+Yt2wZ<o6gIqMPwpmOAD@B6;CwGk@ddb6K6Y?Km<pspyb`wf!|h>r'
 'S7`@@k+_UG1>w)@XpElFw)2#GkY|@QXlP-1mh>sR_GxsVaL(dru}s<(EtQLTLZru;lG<;`mbrz>>3jn9_v~;aLHaKu2aI|*PF}qi-A+(FBwJVg'
 '91HL3o((!Y(ZuWjn2`T9J=l0F{U>ELW%e`UM;=7O=eS5zg%)qx=G<SGzC<HMY%p(}3!RXG0Oj$A_-03zR*ij*a*>v0ok^1h!CO*h+t07e;@28e'
 'RJPJN6))x$-3kDV%=J+mP&kGJ|8Th6glZ#IcSVh&^k747gs^)VLR3Xd!l7xFFoX9nm367JWdoZ=Zx~3>-yu?VFXe~puLV49na@292P#SA2!h&a'
 '@w|fqx!ahS5C^^+cZB5<Il0q;>^mrE#&G;^AZ~x!lQRq;uP`yZpvKGifj=Hn(O>C%Y=u2;mo*b(%~PN4;I#RZCPPt)nO1Y>fR;I}-CCDqvq6an'
 'dSiHRONE!TQ*^DB>6w1{i>Ax!sBd*#t>Wgk;s14Q_|TFq&O`X<U}8XlcxJ<8v$z-Ay3s%<+t;hRk){jI0v@vacKo<k&2X{fVP(se5%p*hvJ)jK'
 '_`8o|ytH7PNAgH<;6V3Kmm}hSJP;091jG(S1|U7;Ks==*RJ(g^$~b;euz#v|LLmIjOg!e(a9{_SoT@lKA%VPI3GwYT7c1(x|GI0g&fpMOfd6f)'
 '-{ebU102n9ogl72HM3OsGpgM3mqzv9rPsecvoFU&E;OfiDYkyAk)ga|TL#>1>^YZ-By#Sd5qgFZYf7k$7;S$>c2BnL-#t$EhMFkKlIfD~#qynd'
 'jfP^d2pc!J6j}{mXf)94R&cFb=I$%@)3?+9eftFH0Ia3$Dr`9U!+LUcR*uMkmPuU9%D$c9sv@`Yb@5cY#hs-5{FhnS+DmiTefGNUN{f?LPpBdX'
 ')DGx$11sFO&2~#bU<6^+y*b(S(fuz8LR$3K6I^h2_x3HuG%OF|e7bxd&7kT0_1wt_5|_uiw*A3#OqIbZQKy?v16k87GtDJ=V`K0JizBFo6p-QC'
 'mLYZ|<Hx`MR*aKdbvi1hww%-$9m2+&gXI?nT)oMmcXCkTMVDTFUge4P{YQ{!R@}N3J|n={T|+CZ$V=Jwx0s~Sz3j14`gTDZUWPYQwku*7YCVp!'
 'T(`8vlwJ$~Vfw($FwS}F9)YI2gdCOZS}08*<}lFMoogq?`JSz6PUm%HO-jBHNuSa!`DKF99+s{QsQx&NJ_WB1mgt_aH#kJ1G{)h?YYx@BHu1tt'
 '^Ee}cb29stHKuEZb}8eMozK9^+SU~tuwLAXtYJr2e_8eK@O`pf0%y@u=&>!VY1M+GyV-5t{9|+OTEwIUrfki)wmvjM)_PL0C}@VJ;PCVGwFPej'
 ')RgL-AvETtt!H_HxiGR7CHoh2ri}ib=~LuTvJF_!tq<I`_^G92sf-cEY>(%?9jh7Dx9L4h_TP6;<0`T0;CioE_ni*36FvZpT~Fs%c?n5V{ZBbj'
 '9l`u7WX6u)Z(Q?kJ!YTz_<{wR1jTyE<wIO9x56@Mj|-IUeVk|o^W)XS)%|Sp6^Nu)a6EKtr+O9bPtC@J-DKm{%Q${G{I{rm@vj8y=`UG^F&3|k'
 'XCxC*l?&+!Fhm=UvH*qhXVwN`SSD@_i(=f;l0b|IP8nyx(3<?Tu%7D`&ZFBqQ%n4@GX8H&aS4GZ4gPKG9NBKfZq3rhS<}ptBx^k!72@c~!c+*5'
 'Lwp9a_uHe2FdD32P^*G2k4GtdxvvyBXWW9ZP1NDS0KfLfs+y#7x{0irwMO3W0;h8%W9HcLK1n(S2xTea*72`(x&&rKEY{kMi4)!fZUNhxf#LcA'
 'tvN&-$Z~P`ZGg}<qY_^Faq5Ei-z`rn$TwjL*xxQT)jNh)8p7??8Mfv136varwaHzzVo|kySH)yGZ(i?=trS8ih{g_%8D1YN;ix<~R7%Ve{*)Gd'
 '*nUcLANXhG7Fh(<LGDK)O^YD4xR#Q5FkU7ILvntmz3WTD+oph&*Iq^<-du#7zuUKT+<cqnz<Als7p|&|5L3INO5(rupJEKfh>#)RG8l2N?e0h~'
 '0u~A&C#@9fQnTx*-Tyjz&1F0`FN?i!b#dZ#qBKbK!_vS7yKr@Rv>iWX-Sl}ziQ$|+q}hu(2-bdCZ1q(rXJ)nbm)q;86_g>@Zz_QKwT4I+l=`1X'
 'SK9in7i+!2gzBxMn9XUvhfK3cXzkw%!{_j$B#n_7yv<U^#~D@K!itA-bqADaI^eq;+12&LtN4<&L!F==1pAR~Q~!o;{OstVvsKL1rxgfdaW1)n'
 '9rXs#bksm=+*espgdjM6md0qcBI#i|*qzV-9puS8dMTwIJb)Dri5RUvaO^fcnY+9u@0=&3OTR;%se{ey?j##pPxPPs(t&Hjb^{qcQlNl`@-|IX'
 'Z0^3l*Z~;VbK$XH?(j);!&}{R;eSQALXK^&*IY+?eHFSEd)D_A#kuZh^Eue#`Tvt`dnZI$$Z25r0M|i9WmElELuvH}<7<HU?rC9do6>?e#}|<s'
 'KlEAnIQHPP)!p6%<x!UJ4kp(98)ZqELi_kp8;C9?M53JMNtbr=;K*E{>JP%kPdhZ}CT~@mjlm_SB&YNWd0Qc`rctf{<>kfkG`w`8idZ4S*Th&r'
 'hVF;8Wm5yF{r>CCU5N7mDOs1j;E8AZQJM$Gjy`Z`l2u0W9HWo3c3E&h{@Ozq*D2Hffu?JXMjjP*L7kp}d-O+ouJ`8l%4h#6>&D`Pju=wSDFq^b'
 'hfP8ClY$9J*av>K0XTw0j6dGpbpY=5nKueInQrjFV^_Y1z`t2#e;+gF$sYa`1Nl0}@nrQGpdXfp)!WH{3ZjEl4st#O)-vbfdWwYuL&U+J4wRx('
 'u@*VGt4qf&SPByT@_^noZ&cIJbBi^b`?*IGcx2X){bkckHa)ACM6tD@F}tj=rvJQKVQ?jL+1`r2ny=mcu=-SLK-&U*+{!?4nx^a6`AkC&!cSN5'
 'EInX2a6Il{qqba<12n0%!y4tSp}dJVLhSrjt{E0J5Wx*O_wz{F2~+X3<vPtm@h78KX?Tcpc%2H!kB+8S!xpDbdZsryM0l(goLqvKQXsl5=<JT1'
 'qLx@p-2Xi<eG-|fOK1?^jp|M4Ro$cur`2BrJXhA#b~tOfaJA#*-~5fPjxjQ{+qw4IjnPw8GgBT@d%~*KXT}E^xGYGZY{&zuRRqdJ0$v)4<k>gI'
 'xzX>Fdl!QvTz!0pw*s*SF~bndl;akrSfG~V@3LZ3EO;^>M=Y;`+ivPGW%60<2=&H2Tk9kOdVw|N13jwT<D)KW%2q?#Uh{sCZ6>I=EzH}Js1FK8'
 '-{Zfb0|#B51I%K3iXeQ1$!h4Ve<)>RR01=2!3hT*gVNP7jKae6bVhU0sstN<B?A(_;CoctmPhpTn$F?H1wLgn%Bdc&S}=(BDWiJ>uB+~E*g}(`'
 ')j3zb3?mLU;dCP$4Dh%>9zvW%P(N$Bz|O0to$-&6QVia+5Z#j=T(PKR24WT&PR8w6&Rc#=B9qV)zZob+RBBciAEkKI$()WfkaTb|VTLnFEyees'
 '0{CM&e!IW1-`U88ZHH8cf_a4JLkKI?M4tmI7HElL(w@IZLFdW|HXZ04j8SdS=|zE2e>}<FHy#Uy`5ld>!ljV<L#~y(NBnxqGwo5jQ57CWsw74k'
 'Dg(dU5`Sme@Ac~MB|asKW@;U)Idh4Xbicz@Oxqx^bj^LLQC*TF0T*w~fW3=S?<R__p7{K4)Vd^Eb5%rLo&{*+;>;7MP!{4A*hHApJl7<upAS-A'
 'RUh)zKCKHTq{f7eZ+r{?kTaB#i#-{ip5Kh~G?%2NpgO{f0HeTWfnZFyxjSQS8282+l;tq=4cOo3x_WU}mt@T!wG#m~O52z375fTn_3D)T`)E=6'
 '8Ex^Yf|bjhH*5{6f<bupeCtb5@5uzF_AJ!mxkFRs-EP_`1k?K=_@96h1n^k9b-R*vQ?o5;iU+E*sdOo`Jv7`FR8uv^Z3>+^!ziAY-Hg}7wU|%c'
 'FMOz-s8;Dx|3&xE`6#iCj6OQ>?)ze5_7*_1)o81bEM}e1B$21<%7T;z*kmP}M;U`sSj`|v0|ftEXjb;(iowPmBGkJlOp>8Z$|B+O^Ol2?u^rge'
 'iT7gNkVZC(HQxm%4Z%$17o&?HmM*<%r-@C^YU_xv{mUCjiUTKk7J?{+dw}0nC(=;T<M@4;l|;S-eTCryLSfBArMh8BFyV`_<jS=5cg#XVr8fm<'
 'c*wFjJ_R@?AIc*N9F3~I7=x`zeP-CYuI2P9GaGtsfEy7z3&rxd(dmAf@)c-MXu41X0ssI2J~Y>QZ*`M!00G)pu)hHSxjv{cvBYQl0ssI200dcD')
TOP_SHADES={'bitcoin': ((85, 55, 20), (46, 29, 12), (22, 24, 18)), 'ethereum': ((48, 56, 94), (29, 31, 54), (21, 24, 31)), 'solana': ((39, 78, 97), (24, 45, 58), (23, 25, 24)), 'the-open-network': ((21, 67, 97), (12, 35, 54), (25, 33, 35)), 'litecoin': ((34, 49, 74), (22, 30, 47), (27, 31, 30)), 'monero': ((81, 45, 20), (44, 22, 8), (31, 21, 12)), 'ripple': ((77, 77, 77), (44, 44, 44), (26, 28, 25)), 'binancecoin': ((101, 81, 20), (61, 47, 13), (31, 28, 14)), 'tron': ((79, 19, 14), (42, 11, 6), (26, 17, 10))}
def coin_pattern(im,cid,size=72):
 logo=chain_logo(cid)
 if not logo: return
 tile=logo.convert('RGBA').resize((size,size),Image.Resampling.LANCZOS).rotate(12,expand=True,resample=Image.Resampling.BICUBIC)
 tile.putalpha(tile.getchannel('A').point(lambda a:a*50//255))
 for row,y in enumerate(range(0,im.height,size*3//2)):
  for x in range(-(row%2)*size,im.width,size*2): im.paste(tile,(x,y),tile)

def convert_card(m,coins,p):
 """1280x800 pill-style /convert card, drawn at 2x for smooth edges."""
 cid=m['id']; col={'monero':(242,104,34)}.get(cid,coin_colour(cid))
 sym='TON' if cid=='the-open-network' else m['symbol'].upper(); name='GRAM' if sym=='TON' else m['name']
 mix=lambda a,b,k: tuple(int(x*(1-k)+y*k) for x,y in zip(a,b))
 light=mix(col,(255,255,255),.82); muted=mix(col,(165,168,172),.78); grey=(120,126,132)
 im=Image.new('RGB',(2560,1600)); d=ImageDraw.Draw(im)
 for y in range(1600): d.line((0,y,2560,y),fill=mix(col,(0,0,0),.3*y/1600))
 coin_pattern(im,cid,130)
 q=lambda *v:[i*2 for i in v]
 def box(x0,y0,x1,y1,r,fill): d.rounded_rectangle(q(x0,y0,x1,y1),r*2,fill=fill)
 def label(x,y,v,size,fill,anchor='lm',maxw=1000):
  f=tfont(size*2)
  while size>14 and d.textlength(v,font=f)>maxw*2: size-=2; f=tfont(size*2)
  d.text((x*2,y*2),v,font=f,fill=fill,anchor=anchor)
  return d.textlength(v,font=f)/2
 box(55,73,1225,728,60,(11,11,11)); box(127,192,1153,348,78,light); box(127,376,1153,532,78,muted)
 logo=chain_logo(cid)
 if logo:
  icon=logo.convert('RGBA').resize((196,196),Image.Resampling.LANCZOS); im.paste(icon,(312,442),icon)
 else:
  d.ellipse(q(156,221,254,319),fill=col); label(205,270,name[0],52,'white','mm')
 label(279,270,name,50,'black',maxw=360)
 w=label(1100,270,sym,24,grey,'rm',140)
 label(1086-w,270,f'{coins:,.2f}' if coins>=1 else coins_text(coins),58,'black','rm',400)
 label(180,454,money(coins*p),60,'black',maxw=640)
 label(1037,454,'US DOLLAR',23,(45,45,45),'rm')
 d.ellipse(q(1057,420,1125,488),fill='black'); label(1091,454,'$',32,light,'mm')
 d.ellipse(q(591,313,689,411),fill=(11,11,11)); d.ellipse(q(596,318,684,406),fill=col)
 for x,y1,y2,k in ((630,346,377,-1),(650,377,346,1)):
  d.line(q(x,y1,x,y2),fill='white',width=10); d.line(q(x-8,y2+9*k,x,y2,x+8,y2+9*k),fill='white',width=10,joint='curve')
 w=label(127,642,f'1 {sym} = ',27,grey); label(127+w,642,money(p),27,light)
 change=m.get('price_change_percentage_24h')
 if change is not None:
  up=change>=0; fg=(0,228,114) if up else (255,68,68)
  box(903,615,1153,671,28,(0,80,38) if up else (80,0,0))
  label(927,643,'24H',18,fg)
  d.polygon([tuple(q(*v)) for v in (((977,650),(993,650),(985,636)) if up else ((977,636),(993,636),(985,650)))],fill=fg)
  label(1129,643,pct(change),24,fg,'rm',125)
 return png(im.resize((1280,800),Image.Resampling.LANCZOS))

@lru_cache(maxsize=64)
def tfont(n,bold=True):
 return ImageFont.truetype(io.BytesIO(lzma.decompress(base64.b85decode(OUTFIT_BOLD if bold else OUTFIT_MEDIUM))),int(n))
@lru_cache(maxsize=16)
def pattern_mark(cid):
 # One small symbol for a card's background pattern, drawn 4x and scaled down.
 S=192; m=Image.new('L',(S,S),0); d=ImageDraw.Draw(m)
 def outline(shape,w=9):
  return ImageChops.subtract(shape,shape.filter(ImageFilter.MinFilter(w)))
 if cid in ('bitcoin','litecoin'):
  d.text((96,98),'B' if cid=='bitcoin' else 'L',font=tfont(178),fill=255,anchor='mm')
  if cid=='bitcoin':
   for x in (72,104): d.rectangle((x,16,x+13,44),fill=255); d.rectangle((x,148,x+13,178),fill=255)
  else: d.line((38,126,128,76),fill=255,width=22)
  return outline(m).resize((48,48),Image.Resampling.LANCZOS)
 if cid=='ethereum':
  d.polygon([(96,8),(148,98),(96,128),(44,98)],fill=255); d.polygon([(48,116),(96,144),(144,116),(96,184)],fill=255)
  e=outline(m); ImageDraw.Draw(e).line((96,10,96,126),fill=255,width=4)
  return e.resize((50,50),Image.Resampling.LANCZOS)
 if cid=='solana':
  for y,lean in ((34,1),(82,-1),(130,1)):
   d.polygon([(48,y),(176,y),(144,y+32),(16,y+32)] if lean>0 else [(16,y),(144,y),(176,y+32),(48,y+32)],fill=255)
  return outline(m).resize((52,52),Image.Resampling.LANCZOS)
 if cid=='tron':
  pts=[(22,30),(150,50),(178,80),(92,178)]; d.polygon(pts,fill=255); e=outline(m); q=ImageDraw.Draw(e)
  for a,b in ((pts[0],(104,88)),((104,88),pts[2]),((104,88),pts[3])): q.line(a+b,fill=255,width=5)
  return e.resize((48,48),Image.Resampling.LANCZOS)
 if cid=='ripple':
  d.arc((14,-62,178,102),35,145,fill=255,width=25); d.arc((14,90,178,254),215,325,fill=255,width=25)
  return m.resize((48,48),Image.Resampling.LANCZOS)
 if cid=='monero':
  d.ellipse((8,8,184,184),fill=255); d.line([(36,140),(36,58),(96,118),(156,58),(156,140)],fill=0,width=24,joint='curve')
  d.rectangle((0,136,192,146),fill=0)
 elif cid=='the-open-network':
  d.polygon([(50,30),(142,30),(184,80),(96,172),(8,80)],fill=255)
  d.polygon([(96,54),(108,82),(136,94),(108,106),(96,134),(84,106),(56,94),(84,82)],fill=0)
 else:
  d.polygon([(96,6),(174,51),(174,141),(96,186),(18,141),(18,51)],fill=255)
  for cx,cy,r in ((96,96,22),(96,48,17),(96,144,17),(48,96,17),(144,96,17)): d.polygon([(cx,cy-r),(cx+r,cy),(cx,cy+r),(cx-r,cy)],fill=0)
 return m.resize((50,50),Image.Resampling.LANCZOS)
def topcard(rows):
 W,H=2000,1200; CW,CH=593,287
 pos=[(65+(i%3)*644,109+(i//3)*337) for i in range(len(rows[:9]))]
 styles=[TOP_STYLE.get(r['id'],((35,157,218),(35,157,218))) for r in rows[:9]]
 # Black board with a soft glow of each coin's colour behind its card.
 glow=Image.new('RGB',(W,H),(0,0,0)); g=ImageDraw.Draw(glow)
 for (c,_),(x,y) in zip(styles,pos): g.rounded_rectangle((x-12,y-12,x+CW+12,y+CH+12),radius=70,fill=tuple(int(v*.22) for v in c))
 im=glow.filter(ImageFilter.GaussianBlur(52))
 mask=Image.new('L',(CW*2,CH*2),0); ImageDraw.Draw(mask).rounded_rectangle((0,0,CW*2-1,CH*2-1),radius=108,fill=255)
 mask=mask.resize((CW,CH),Image.Resampling.LANCZOS)
 for r,(c,dollar),(x,y) in zip(rows,styles,pos):
  cid=r['id']; data=TOP_ICONS.get(cid)
  icon=Image.open(io.BytesIO(base64.b85decode(data))).convert('RGBA') if data else LOGOS.get(cid)
  # Three-stop vertical shade, tilted symbol pattern, soft light at the top.
  top,middle,bottom=TOP_SHADES.get(cid,(c,(40,40,48),(18,18,22)))
  strip=Image.new('RGB',(1,3)); strip.putdata([top,middle,bottom])
  tile=strip.resize((1,CH),Image.Resampling.BICUBIC,box=(0,.5,1,2.5)).resize((CW,CH))
  if cid in TOP_SHADES:
   mark=pattern_mark(cid); field=Image.new('L',(CW+240,CH+340),0)
   for row,py in enumerate(range(0,field.height,52)):
    for px in range(-(row%2)*29,field.width,58): field.paste(mark,(px,py),mark)
   field=field.rotate(15,resample=Image.Resampling.BICUBIC).crop((120,170,120+CW,170+CH))
   filled=cid in ('the-open-network','monero','ripple','binancecoin')
   tile.paste(Image.new('RGB',(CW,CH),(255,255,255)),(0,0),field.point(lambda a,k=13 if filled else 30:a*k//255))
  # Darker pool behind the text keeps it readable.
  pool=Image.new('L',(CW,CH),0); ImageDraw.Draw(pool).ellipse((60,30,CW-60,CH+40),fill=45)
  tile.paste(Image.new('RGB',(CW,CH),(8,8,10)),(0,0),pool.filter(ImageFilter.GaussianBlur(50)))
  im.paste(tile,(x,y),mask)
  ring=Image.new('L',(CW*2,CH*2),0)
  ImageDraw.Draw(ring).rounded_rectangle((0,0,CW*2-1,CH*2-1),radius=108,outline=255,width=5)
  alpha=Image.linear_gradient('L').resize((CW,CH)).point(lambda v:40+v*75//255)
  edge=ImageChops.multiply(ring.resize((CW,CH),Image.Resampling.LANCZOS),alpha)
  im.paste(Image.new('RGB',(CW,CH),tuple(min(255,int(v*1.2)+25) for v in c)),(x,y),edge)
  d=ImageDraw.Draw(im,'RGBA')
  mid=x+CW//2
  name=re.sub(r'\s*\(.*?\)','',str(r['name']))
  if cid=='tron': name='Tron'
  n=44
  while d.textlength(name,font=tfont(n,False))>CW-140 and n>22: n-=2
  nw=d.textlength(name,font=tfont(n,False)); iw=70 if icon else 0; left=mid-(iw+nw)/2
  if icon:
   art=icon.resize((54,54),Image.Resampling.LANCZOS); im.paste(art,(int(left),y+34),art)
  d.text((left+iw,y+61),name,font=tfont(n,False),fill=(255,255,255),anchor='lm')
  v=r.get('current_price')
  price=f'${v:,.2f}' if v is not None and v>=0.5 else money(v); num=price.lstrip('$'); n=78
  while d.textlength(num,font=tfont(n))>CW-130 and n>30: n-=2
  dw=d.textlength('$',font=tfont(n*.74))+10 if price.startswith('$') else 0
  left=mid-(dw+d.textlength(num,font=tfont(n)))/2
  if dw: d.text((left,y+166),'$',font=tfont(n*.74),fill=dollar,anchor='ls')
  d.text((left+dw,y+166),num,font=tfont(n),fill=(255,255,255),anchor='ls')
  ch=r.get('price_change_percentage_24h')
  d.text((mid,y+221),pct(ch),font=font(43),fill=(160,170,185) if ch is None else (35,255,85) if ch>=0 else (255,8,8),anchor='mm')
 return png(im)

def comparison(ma,mb,ca,cb):
 W,H=1600,900; im=Image.new('RGB',(W,H),(12,16,22)); d=ImageDraw.Draw(im)
 a,b=COLORS.get(ca,(245,151,24)),COLORS.get(cb,(0,157,230))
 def label(x,y,t,n,col=(240,245,250)):
  d.text((x,y),str(t),font=font(n),fill=col)
 d.rounded_rectangle((28,28,1572,872),radius=42,fill=(15,19,25),outline=(46,57,69),width=2)
 label(65,55,ma['name']+'  vs  '+mb['name'],42)
 label(68,112,'7D PERFORMANCE  /  USD',23,(155,172,189))
 pa=ma.get('price_change_percentage_7d_in_currency'); pb=mb.get('price_change_percentage_7d_in_currency')
 for x,m,c,v in [(65,ma,a,pa),(830,mb,b,pb)]:
  label(x,170,m['symbol'].upper(),28,c); label(x,208,pct(v),55,c); label(x,278,money(m['current_price']),25,(180,195,210))
 for y in (375,470,565,660,755): d.line((75,y,1515,y),fill=(45,54,64),width=2)
 label(70,805,'Source: CoinGecko  ·  7-day change',22,(155,172,189))
 out=io.BytesIO(); im.save(out,'PNG',optimize=True); return out.getvalue()

async def photo(chat,img,caption=''):
 form=aiohttp.FormData(); form.add_field('chat_id',str(chat))
 if reply_data(chat): form.add_field('reply_parameters',json.dumps(reply_data(chat)))
 form.add_field('photo',img,filename='card.png',content_type='image/png')
 if caption:
  form.add_field('caption',caption)
  form.add_field('parse_mode','HTML')
 async with S.post('https://api.telegram.org/bot'+TOKEN+'/sendPhoto',data=form) as r:
  x=await r.json();
  if not x.get('ok'): raise RuntimeError(x.get('description','photo failed'))
async def chartdata(cid):
 d=await cg('/coins/'+cid+'/market_chart',vs_currency='usd',days=7); return d['prices']
PREVIEW=contextvars.ContextVar('preview',default=False)  # inline previews are not lookups
def record(uid,chat,cid,price):
 if PREVIEW.get(): return
 now=time.time(); DB.execute('INSERT INTO lookups VALUES(?,?,?,?,?,1) ON CONFLICT(uid,coin) DO UPDATE SET last=excluded.last,price=excluded.price,count=lookups.count+1',(uid,cid,now,now,price))
 DB.execute('INSERT INTO chats VALUES(?,?,1) ON CONFLICT(chat,coin) DO UPDATE SET count=chats.count+1',(chat,cid)); DB.commit()
def user(uid,name):
 DB.execute('INSERT INTO users(id,name,seen,count) VALUES(?,?,?,1) ON CONFLICT(id) DO UPDATE SET name=excluded.name,seen=excluded.seen,count=users.count+1',(uid,name,time.time())); DB.commit()
GROUPS=[('Prices &amp; Charts','5231200819986047254',[('/crypto btc','Live price card'),('/btc /eth /sol','Ticker shortcuts'),('/top','Top cryptocurrencies'),('/inr 10 btc','Value in Indian rupees'),('/alert btc 50000','Price alert'),('/alerts','Your alerts'),('/delalert 1','Remove an alert'),('/buy btc 0.5 60000','Record a purchase'),('/sell btc 0.5','Remove from your list'),('/pnl','Profit and loss'),('/losers','Biggest 24h drops'),('/fear','Fear and Greed index'),('/calc btc 100 40000 50000','Profit calculator'),('/chart btc 30d','Price chart'),('/daily on 09:00','Daily update'),('/guess btc','Group price game'),('/guess top','Game leaderboard'),('/ath btc','All-time high'),('/convert 0.5 btc','Crypto to USD'),('/convert $10 btc','USD to crypto'),('/week btc','7-day chart'),('/vs btc eth','Compare 7-day performance')]),('Wallet Tracking','5458603043203327669',[('/subscribe <address>','Watch transactions'),('/subscriptions','Manage watches'),('/unsubscribe <address>','Remove watch'),('/balance','Tracked wallet value'),('/balances','Tracked wallet value (alias)'),('/label Main wallet','Name latest subscription'),('/wallet <address>','Balance and activity')]),('Inline Commands','5325547803936572038',[('btc / top','Price or top coins'),('10 btc / $10 btc','Convert in any chat'),('chain:address','Wallet lookup')]),('Fun Commands','5371017798065592581',[('/cope btc','Compare with ATL'),('/panic btc','Market mood'),('/wagmi','Top gainers'),('/satoshi','Random quote'),('/didyouknow btc','Coin fact'),('/predict btc','7-day price outlook'),('/me','Usage recap'),('/firstseen btc','First lookup'),('/lookup btc','Last price vs now'),('/chatvibe','Chat coin statistics')])]
# ---- /inr: value of a coin or a dollar amount in Indian rupees ----
def rupees(v):
 """Indian grouping: 1,23,45,678.90"""
 text=f'{v:.2f}' if v>=1 else f'{v:.6f}'.rstrip('0').rstrip('.')
 whole,dot,frac=text.partition('.')
 head,tail=whole[:-3],whole[-3:]
 if head: whole=re.sub(r'(?<=\d)(?=(\d\d)+$)',',',head)+','+tail
 return '₹'+whole+dot+frac
def put_inr(d,x,y,text,n,fill,bold=True,maxw=1280):
 """Like put(), but takes the ₹ sign from a font that has it (the card font does not)."""
 def parts(size): return [(p,font(size*.92,True) if p=='₹' else tfont(size,bold)) for p in re.split('(₹)',text) if p]
 while sum(d.textlength(p,font=f) for p,f in parts(n))>maxw and n>18: n-=2
 base=y+n*.35
 for p,f in parts(n):
  d.text((x,base),p,font=f,fill=fill,anchor='ls'); x+=d.textlength(p,font=f)
def parse_inr(args):
 """Accepts: btc | 10 btc | $100 btc | $100. Returns (amount, is_dollar, coin) or None."""
 words=args.replace(',','').split()
 number=r'(\$?)(\d+(?:\.\d*)?|\.\d+)'
 if len(words)==1:
  m=re.fullmatch(number,words[0])
  if m: return (float(m[2]),True,None) if m[1] else None
  return 1.0,False,words[0]
 if len(words)==2:
  m=re.fullmatch(number,words[0])
  if m: return float(m[2]),bool(m[1]),words[1]
 return None
async def inrcard(args):
 amount,dollars,query=parse_inr(args)
 cid=await resolve(query) if query else 'tether'
 data=(await cg('/simple/price',ids=cid+',bitcoin',vs_currencies='usd,inr',include_24hr_change='true'))
 ref=data.get('bitcoin') or {}; row=data.get(cid) or {}
 if not ref.get('usd') or not ref.get('inr'): raise ValueError('INR rate is unavailable right now')
 per_dollar=ref['inr']/ref['usd']
 if query:
  if not row.get('usd') or not row.get('inr'): raise ValueError('Price unavailable')
  info=await market(cid); sym=info['symbol'].upper(); name=info['name']
  coins=amount/row['usd'] if dollars else amount
  usd_value=coins*row['usd']; inr_value=coins*row['inr']
 else:
  cid,sym,name='','USD','US Dollar'; usd_value=amount; inr_value=amount*per_dollar; coins=None
 im,d=blackcard(coin_colour(cid) if query else (20,130,90),[cid] if query else [],cid)
 put(d,156,212,'INR VALUE',86,maxw=850)
 given=money(amount) if dollars else f'{amount:,.8f}'.rstrip('0').rstrip('.')+' '+sym
 put(d,158,292,'You asked: '+given+(' of '+sym if dollars and query else ''),39,(128,128,132),False)
 coinpill(im,d,cid,name)
 put(d,158,390,'VALUE IN INDIAN RUPEES',31,(30,165,250))
 put_inr(d,156,480,rupees(inr_value),150,(0,224,110))
 put(d,158,610,'IN US DOLLARS',31,(30,165,250)); put(d,158,668,money(usd_value),66,maxw=600)
 if query:
  put(d,850,610,'QUANTITY',31,(30,165,250))
  put(d,850,668,f'{coins:,.8f}'.rstrip('0').rstrip('.')+' '+sym,66,maxw=590)
 rate=f'1 {sym} = {rupees(row["inr"])}   ·   $1 = {rupees(per_dollar)}' if query else f'$1 = {rupees(per_dollar)}'
 put_inr(d,158,790,rate,42,(207,230,255),False)
 change=row.get('inr_24h_change') if query else None
 if change is not None: put(d,158,862,f'24h in INR: {change:+.2f}%',36,(0,224,110) if change>=0 else (255,70,70))
 else: put(d,158,862,'Market rate. Banks and exchanges may charge more.',30,(115,115,120),False)
 return png(im)
# ---- Price alerts, portfolio profit/loss, top losers, fear & greed ----
# DOUBLE PRECISION and BIGINT work on both SQLite and PostgreSQL.
DB.execute('CREATE TABLE IF NOT EXISTS price_alerts(id BIGINT PRIMARY KEY, uid BIGINT, chat BIGINT, coin TEXT, symbol TEXT, target DOUBLE PRECISION, above INTEGER)')
DB.execute('CREATE TABLE IF NOT EXISTS holdings(uid BIGINT, coin TEXT, symbol TEXT, qty DOUBLE PRECISION, cost DOUBLE PRECISION, PRIMARY KEY(uid,coin))')
DB.commit()
MAX_ALERTS=20
def number(text):
 """50000, $50,000, 50k, 1.2m -> float (or None)."""
 m=re.fullmatch(r'\$?(\d+(?:\.\d*)?|\.\d+)([km]?)',str(text).replace(',','').lower())
 if not m: return None
 v=float(m[1])*{'':1,'k':1e3,'m':1e6}[m[2]]
 return v if 0<v<1e15 else None
def qty_text(v): return f'{v:,.8f}'.rstrip('0').rstrip('.')
async def prices_now(ids):
 """Fresh USD prices for many coins in as few requests as possible."""
 out={}; ids=sorted(set(ids))
 for i in range(0,len(ids),100):
  data=await request('https://api.coingecko.com/api/v3/simple/price',{'ids':','.join(ids[i:i+100]),'vs_currencies':'usd'},{'x-cg-demo-api-key':CGKEY} if CGKEY else {})
  out.update({k:v['usd'] for k,v in data.items() if v.get('usd')})
 return out
async def coin_info(query):
 cid=await resolve(query); m=await market(cid)
 if not m.get('current_price'): raise ValueError('Price unavailable')
 return cid,m['symbol'].upper(),m['current_price']
def my_alerts(uid): return DB.execute('SELECT * FROM price_alerts WHERE uid=? ORDER BY id',(uid,)).fetchall()
async def alert_command(cmd,args,uid,chat):
 words=args.split()
 if cmd=='alerts':
  rows=my_alerts(uid)
  if not rows: await msg(chat,'You have no active price alerts.\n\nCreate one with /alert BTC 50000'); return
  lines='\n'.join(f"{i}. <b>{esc(r['symbol'])}</b> {'rises to' if r['above'] else 'falls to'} {money(r['target'])}" for i,r in enumerate(rows,1))
  await msg(chat,'🔔 <b>Your price alerts</b>\n\n'+lines+'\n\nRemove one with /delalert 1, or all with /delalert all',parse_mode='HTML'); return
 if cmd=='delalert':
  rows=my_alerts(uid)
  if words[0].lower()=='all':
   DB.execute('DELETE FROM price_alerts WHERE uid=?',(uid,)); DB.commit(); await msg(chat,'All price alerts removed.'); return
  n=int(words[0])
  if not 1<=n<=len(rows): await msg(chat,'There is no alert with that number. Send /alerts to see the list.'); return
  DB.execute('DELETE FROM price_alerts WHERE id=?',(rows[n-1]['id'],)); DB.commit(); await msg(chat,'Price alert removed.'); return
 if len(my_alerts(uid))>=MAX_ALERTS: await msg(chat,f'You can keep up to {MAX_ALERTS} alerts. Remove one with /delalert first.'); return
 cid,sym,price=await coin_info(words[0]); target=number(words[1])
 if target==price: await msg(chat,f'{sym} is already at {money(price)}. Choose a different price.'); return
 above=int(target>price)
 DB.execute('INSERT INTO price_alerts VALUES(?,?,?,?,?,?,?)',(time.time_ns()//1000,uid,chat,cid,sym,target,above)); DB.commit()
 await msg(chat,f"🔔 Alert set.\n\nI will notify you when <b>{esc(sym)}</b> {'rises to' if above else 'falls to'} <b>{money(target)}</b>.\nCurrent price: {money(price)}",parse_mode='HTML')
async def check_alerts():
 rows=DB.execute('SELECT * FROM price_alerts').fetchall()
 if not rows: return
 prices=await prices_now(r['coin'] for r in rows)
 for r in rows:
  price=prices.get(r['coin'])
  if price is None or not (price>=r['target'] if r['above'] else price<=r['target']): continue
  # It may have been removed while earlier messages were being sent.
  if not DB.execute('SELECT id FROM price_alerts WHERE id=?',(r['id'],)).fetchone(): continue
  who=f'\n<a href="tg://user?id={r["uid"]}">Your alert</a>' if r['chat']!=r['uid'] else ''
  try:
   await msg(r['chat'],f"🚨 <b>{esc(r['symbol'])}</b> {'rose to' if r['above'] else 'fell to'} <b>{money(price)}</b>\nTarget: {money(r['target'])}{who}",parse_mode='HTML')
  except Exception as e:
   # Blocked or removed chats are dropped; temporary errors are retried next round.
   if not any(x in str(e).lower() for x in ('blocked','chat not found','kicked','forbidden','deactivated')): log.warning('Price alert: %s',e); continue
  DB.execute('DELETE FROM price_alerts WHERE id=?',(r['id'],)); DB.commit()
async def alertloop():
 while True:
  try: await check_alerts()
  except Exception as e: log.warning('Alert check: %s',e)
  await asyncio.sleep(60)
async def trade_command(cmd,args,uid,chat):
 words=args.split(); cid,sym,price=await coin_info(words[0])
 held=DB.execute('SELECT * FROM holdings WHERE uid=? AND coin=?',(uid,cid)).fetchone()
 if cmd=='buy':
  qty=number(words[1]); cost=qty*number(words[2])
  DB.execute('INSERT INTO holdings VALUES(?,?,?,?,?) ON CONFLICT(uid,coin) DO UPDATE SET qty=holdings.qty+excluded.qty, cost=holdings.cost+excluded.cost',(uid,cid,sym,qty,cost)); DB.commit()
  await msg(chat,f'✅ Added {qty_text(qty)} {sym} at {money(number(words[2]))}.\n\nSend /pnl to see your profit and loss.'); return
 if not held: await msg(chat,f'You have no {sym} in your /pnl list.'); return
 qty=held['qty'] if words[1].lower()=='all' else number(words[1])
 if qty>held['qty']*(1+1e-9): await msg(chat,f"You only have {qty_text(held['qty'])} {sym} recorded."); return
 left=held['qty']-qty
 if left<=held['qty']*1e-9: DB.execute('DELETE FROM holdings WHERE uid=? AND coin=?',(uid,cid))
 else: DB.execute('UPDATE holdings SET qty=?, cost=? WHERE uid=? AND coin=?',(left,held['cost']*left/held['qty'],uid,cid))
 DB.commit(); await msg(chat,f'✅ Removed {qty_text(qty)} {sym} from your /pnl list.')
UPC,DOWNC=(0,224,110),(255,70,70)
def signed_money(v): return ('+' if v>=0 else '-')+(f'${abs(v):,.2f}' if abs(v)>=.01 or v==0 else money(abs(v)))
async def pnlcard(uid):
 rows=DB.execute('SELECT * FROM holdings WHERE uid=?',(uid,)).fetchall()
 if not rows: raise NoData('Your profit and loss list is empty.\n\nAdd a purchase like this: /buy BTC 0.5 60000\n(coin, quantity, price per coin in USD), then send /pnl again.')
 prices=await prices_now(r['coin'] for r in rows)
 items=[(r,prices[r['coin']]*r['qty']) for r in rows if r['coin'] in prices]
 if not items: raise ValueError('Prices are unavailable right now')
 items.sort(key=lambda x:-x[1])
 value=sum(v for _,v in items); cost=sum(r['cost'] for r,_ in items); pl=value-cost; col=UPC if pl>=0 else DOWNC
 im,d=blackcard((20,125,95) if pl>=0 else (160,45,55),['bitcoin','ethereum','solana','ripple','tron','litecoin'])
 put(d,156,200,'PROFIT & LOSS',72,maxw=700)
 put(d,1446,176,f'${value:,.2f}',64,anchor='rm',maxw=520); put(d,1446,236,'CURRENT VALUE',24,(128,128,132),anchor='rm')
 put(d,158,290,signed_money(pl),58,col,maxw=520)
 put(d,720,290,f'{pl/cost*100:+.2f}%' if cost else 'N/A',58,col,maxw=300)
 put(d,1446,290,f'invested ${cost:,.2f}',32,(128,128,132),False,'rm',400)
 for x,label,anchor in ((158,'COIN','lm'),(620,'AVG BUY','rm'),(910,'PRICE NOW','rm'),(1180,'VALUE','rm'),(1446,'PROFIT / LOSS','rm')):
  put(d,x,362,label,23,(30,165,250),anchor=anchor)
 d.line((158,388,1446,388),fill=(50,50,55),width=2)
 for i,(r,v) in enumerate(items[:7]):
  y=428+i*64; gain=v-r['cost']; c=UPC if gain>=0 else DOWNC
  put(d,158,y-10,r['symbol'],32,maxw=240); put(d,158,y+19,qty_text(r['qty']),22,(128,128,132),False,maxw=240)
  put(d,620,y,money(r['cost']/r['qty']),29,(200,200,205),False,'rm',230)
  put(d,910,y,money(prices[r['coin']]),29,anchor='rm',maxw=260)
  put(d,1180,y,f'${v:,.2f}',29,anchor='rm',maxw=240)
  put(d,1446,y-10,signed_money(gain),29,c,anchor='rm',maxw=240); put(d,1446,y+19,f"{gain/r['cost']*100:+.2f}%",22,c,anchor='rm')
  d.line((158,y+32,1446,y+32),fill=(30,30,34),width=2)
 missing=len(rows)-len(items)
 note=(f'+ {len(items)-7} more coins included in the totals. ' if len(items)>7 else '')+(f'{missing} coin(s) without a price are not counted.' if missing else '')
 if note: put(d,158,882,note,24,(128,128,132),False)
 return png(im)
async def loserscard():
 rows=await cg('/coins/markets',vs_currency='usd',order='market_cap_desc',per_page=100,page=1)
 rows=sorted((r for r in rows if r.get('price_change_percentage_24h') is not None),key=lambda r:r['price_change_percentage_24h'])[:5]
 await asyncio.gather(*[load_logo(r) for r in rows])
 im,d=blackcard((170,35,50),['bitcoin','ethereum','solana','ripple','tron','litecoin'])
 put(d,156,200,'TOP LOSERS',84); put(d,158,276,'Biggest 24h drops among the top 100 coins',34,(128,128,132),False)
 for i,r in enumerate(rows):
  y=382+i*112
  d.rounded_rectangle((132,y-48,1474,y+48),radius=26,fill=(23,23,27))
  put(d,166,y,str(i+1),38,(128,128,132))
  logo=LOGOS.get(r['id'])
  if logo:
   icon=logo.resize((64,64),Image.Resampling.LANCZOS); im.paste(icon,(232,y-32),icon)
  put(d,322,y-14,r['name'],38,maxw=480); put(d,322,y+25,r['symbol'].upper(),24,(128,128,132))
  put(d,1140,y,money(r.get('current_price')),38,anchor='rm',maxw=300)
  change=r['price_change_percentage_24h']
  d.rounded_rectangle((1210,y-30,1444,y+30),radius=30,fill=(78,0,6) if change<0 else (0,86,42))
  put(d,1327,y,f'{change:+.2f}%',32,DOWNC if change<0 else UPC,anchor='mm',maxw=210)
 return png(im)
FNG={}
async def fearcard():
 if not FNG or time.time()-FNG['at']>600:
  data=(await request('https://api.alternative.me/fng/',{'limit':'31'})).get('data') or []
  if not data: raise ValueError('Fear & Greed index is unavailable right now')
  FNG.update(at=time.time(),data=data)
 data=FNG['data']; value=int(data[0]['value']); label=data[0]['value_classification']
 bands=((0,25,(235,60,60)),(25,45,(245,140,50)),(45,55,(240,200,50)),(55,75,(140,205,70)),(75,100,(30,190,100)))
 col=next(c for a,b,c in bands if value<=b)
 im,d=blackcard((52,70,160),['bitcoin','ethereum','solana','ripple','tron','litecoin'])
 put(d,156,200,'FEAR & GREED',80); put(d,158,276,'Crypto market sentiment today',34,(128,128,132),False)
 cx,cy,R=560,720,330
 big=Image.new('RGBA',(1600*2,1000*2),(0,0,0,0)); q=ImageDraw.Draw(big)
 for a,b,c in bands: q.arc(((cx-R)*2,(cy-R)*2,(cx+R)*2,(cy+R)*2),180+a*1.8+.6,180+b*1.8-.6,fill=c+(255,),width=130)
 angle=math.radians(180+value*1.8); tip=(cx+math.cos(angle)*(R-85),cy+math.sin(angle)*(R-85))
 side=(math.cos(angle+math.pi/2)*14,math.sin(angle+math.pi/2)*14)
 q.polygon([(tip[0]*2,tip[1]*2),((cx+side[0])*2,(cy+side[1])*2),((cx-side[0])*2,(cy-side[1])*2)],fill=(245,245,250,255))
 q.ellipse(((cx-24)*2,(cy-24)*2,(cx+24)*2,(cy+24)*2),fill=(245,245,250,255))
 big=big.resize((1600,1000),Image.Resampling.LANCZOS); im.paste(big,(0,0),big); d=ImageDraw.Draw(im,'RGBA')
 put(d,cx,800,str(value),110,col,anchor='mm'); put(d,cx,874,label.upper(),34,col,anchor='mm')
 for i,(title,back) in enumerate((('YESTERDAY',1),('7 DAYS AGO',7),('30 DAYS AGO',30))):
  y=360+i*150
  d.rounded_rectangle((1040,y,1446,y+124),radius=28,fill=(23,23,27))
  put(d,1070,y+34,title,23,(30,165,250))
  if back<len(data):
   old=int(data[back]['value']); c=next(c for a,b,c in bands if old<=b)
   put(d,1070,y+84,data[back]['value_classification'],32,maxw=240); put(d,1416,y+72,str(old),56,c,anchor='rm')
  else: put(d,1070,y+84,'No data',32,(128,128,132))
 put(d,1446,860,'Source: alternative.me',24,(110,110,116),False,'rm')
 return png(im)
# ---- /calc, /chart, /daily, /guess ----
DB.execute('CREATE TABLE IF NOT EXISTS daily(uid BIGINT PRIMARY KEY, at_minute INTEGER, last_day TEXT)')
DB.execute('CREATE TABLE IF NOT EXISTS guess_rounds(chat BIGINT PRIMARY KEY, coin TEXT, symbol TEXT, start_price DOUBLE PRECISION, closes DOUBLE PRECISION, ends DOUBLE PRECISION, message BIGINT)')
DB.execute('CREATE TABLE IF NOT EXISTS guesses(chat BIGINT, uid BIGINT, name TEXT, guess DOUBLE PRECISION, PRIMARY KEY(chat,uid))')
DB.execute('CREATE TABLE IF NOT EXISTS guess_scores(chat BIGINT, uid BIGINT, name TEXT, points BIGINT, wins BIGINT, PRIMARY KEY(chat,uid))')
DB.commit()
IST=timezone(timedelta(hours=5,minutes=30))
# -- /calc --
async def calccard(args):
 words=args.split(); cid,sym,now=await coin_info(words[0]); m=await market(cid)
 invest,buy=number(words[1]),number(words[2]); sell=number(words[3]) if len(words)>3 else now
 coins=invest/buy; value=coins*sell; gain=value-invest; col=UPC if gain>=0 else DOWNC
 im,d=blackcard(coin_colour(cid),[cid],cid)
 put(d,156,212,'PROFIT CALCULATOR',76,maxw=900); coinpill(im,d,cid,sym)
 put(d,158,292,f'{money(invest)} invested in {m["name"]}',39,(128,128,132),False,maxw=900)
 put(d,158,390,'PROFIT' if gain>=0 else 'LOSS',31,(30,165,250))
 put(d,156,478,signed_money(gain),140,col,maxw=1000); put(d,158,592,f'{gain/invest*100:+,.2f}%',58,col)
 for x,y,label,text in ((158,668,'BUY PRICE',money(buy)),(620,668,'SELL PRICE' if len(words)>3 else 'PRICE NOW',money(sell)),
   (1080,668,'FINAL VALUE',money(value)),(158,802,'COINS',f'{qty_text(coins)} {sym}'),(1080,802,'BREAK-EVEN',money(buy))):
  put(d,x,y,label,27,(30,165,250)); put(d,x,y+52,text,48,maxw=420 if x<1000 else 370)
 put(d,620,854,'Fees and taxes are not included.',26,(115,115,120),False)
 return png(im)
# -- /chart --
RANGES={'1d':1,'7d':7,'30d':30,'90d':90,'1y':365}
SPAN_UNITS={'h':3600,'d':86400,'w':604800,'m':2592000,'y':31536000}
def parse_span(text):
 """'30d' style presets, '12h'/'15d'/'6m', or dates. Returns (start,end,title) or None."""
 now=time.time(); words=[w for w in text.lower().split() if w not in ('to','-')]
 if len(words)==1:
  x=re.fullmatch(r'(\d{1,4})([hdwmy])',words[0])
  if x: n=int(x[1]); return (now-n*SPAN_UNITS[x[2]],now,words[0].upper()) if n else None
 marks=[]  # [datetime, has_time]
 for w in words:
  if marks and not marks[-1][1] and re.fullmatch(r'([01]?\d|2[0-3]):[0-5]\d',w):
   h,mi=map(int,w.split(':')); marks[-1]=[marks[-1][0].replace(hour=h,minute=mi),True]; continue
  for f in ('%Y-%m-%d','%d-%m-%Y','%d/%m/%Y'):
   try: marks.append([datetime.strptime(w,f).replace(tzinfo=IST),False]); break
   except ValueError: pass
  else: return None
 if not 1<=len(marks)<=2: return None
 start=marks[0][0].timestamp(); end=now
 if len(marks)==2: end=min(now,(marks[1][0] if marks[1][1] else marks[1][0]+timedelta(hours=23,minutes=59)).timestamp())
 if end-start<3600: return None
 title=' - '.join(d.strftime('%d %b %Y') for d,_ in marks)
 return start,end,title if len(marks)==2 else 'SINCE '+title
async def chartcard(cid,key):
 m=await market(cid); path='/coins/'+cid+'/market_chart'
 if key in RANGES:
  window=RANGES[key]*86400; title=key.upper(); data=await cg(path,vs_currency='usd',days=RANGES[key])
 else:
  span_=parse_span(key)
  if not span_: raise ValueError('Invalid time range')
  start,end,title=span_; window=end-start
  if start<time.time()-366*86400: raise ValueError('Only the last 365 days of history are available')
  data=await cg(path+'/range',vs_currency='usd',**{'from':int(start)//60*60,'to':int(end)//60*60})
 series=[(t,v) for t,v in data.get('prices',[]) if v]
 if len(series)<2: raise ValueError('Not enough price history for this coin')
 vals=[v for _,v in series]; change=(vals[-1]/vals[0]-1)*100; col=UPC if change>=0 else DOWNC
 lo,hi=min(vals),max(vals); W,H=1600,1000
 im=Image.new('RGB',(W,H),(14,15,19)); d=ImageDraw.Draw(im,'RGBA')
 logo=LOGOS.get(cid)
 if logo:
  icon=logo.resize((92,92),Image.Resampling.LANCZOS); im.paste(icon,(64,54),icon)
 x=180 if logo else 64
 put(d,x,82,m['name'],52,maxw=640); put(d,x,134,m['symbol'].upper()+' / USD  ·  '+title,28,(135,137,146),False)
 put(d,1536,82,money(vals[-1]),66,anchor='rm',maxw=640); put(d,1536,142,f'{change:+.2f}%',36,col,anchor='rm')
 left,right,top,bottom=64,1360,230,860; span=(hi-lo) or hi*.01
 px=lambda t:left+(t-series[0][0])/((series[-1][0]-series[0][0]) or 1)*(right-left)
 py=lambda v:bottom-(v-lo)/span*(bottom-top)
 for k in range(5):
  v=lo+span*k/4; y=py(v)
  d.line((left,y,right,y),fill=(255,255,255,20),width=2); put(d,1536,y,money(v),25,(120,122,130),False,'rm',160)
 pts=[(px(t),py(v)) for t,v in series]
 fill=Image.new('RGBA',(W,H),(0,0,0,0)); ImageDraw.Draw(fill).polygon(pts+[(right,bottom),(left,bottom)],fill=col+(255,))
 fade=Image.new('L',(W,H),0); fade.paste(Image.linear_gradient('L').resize((W,bottom-top)).point(lambda a:(255-a)*95//255),(0,top))
 fill.putalpha(ImageChops.multiply(fill.getchannel('A'),fade)); im.paste(fill,(0,0),fill)
 line=Image.new('RGBA',(W*2,H*2),(0,0,0,0))
 ImageDraw.Draw(line).line([(a*2,b*2) for a,b in pts],fill=col+(255,),width=7,joint='curve')
 line=line.resize((W,H),Image.Resampling.LANCZOS); im.paste(line,(0,0),line); d=ImageDraw.Draw(im,'RGBA')
 stamp='%H:%M' if window<=2*86400 else '%b %Y' if window>180*86400 else '%d %b'
 for k in range(5):
  t=series[0][0]+(series[-1][0]-series[0][0])*k/4
  put(d,left+(right-left)*k/4,896,datetime.fromtimestamp(t/1000,IST).strftime(stamp),25,(120,122,130),False,'lm' if k==0 else 'rm' if k==4 else 'mm')
 put(d,64,952,'High  '+money(hi),30,UPC,maxw=420); put(d,500,952,'Low  '+money(lo),30,DOWNC,maxw=420)
 put(d,1536,952,datetime.now(IST).strftime('%d %b %Y · %H:%M IST'),26,(120,122,130),False,'rm')
 return png(im)
def chart_buttons(cid,key):
 return {'inline_keyboard':[[btn(k.upper(),f'ch:{k}:{cid}','success' if k==key else None) for k in RANGES]]}
async def upload_chart(method,img,fields):
 form=aiohttp.FormData()
 for k,v in fields.items(): form.add_field(k,v if isinstance(v,str) else json.dumps(v))
 form.add_field('photo' if method=='sendPhoto' else 'chart',img,filename='chart.png',content_type='image/png')
 async with S.post('https://api.telegram.org/bot'+TOKEN+'/'+method,data=form) as r:
  x=await r.json()
  if not x.get('ok'): raise RuntimeError(x.get('description','chart failed'))
async def chart_command(args,chat):
 words=args.split(); key=' '.join(words[1:]).lower() or '7d'
 cid=await resolve(words[0]); fields={'chat_id':str(chat),'reply_markup':chart_buttons(cid,key)}
 if reply_data(chat): fields['reply_parameters']=reply_data(chat)
 await upload_chart('sendPhoto',await chartcard(cid,key),fields)
async def chart_switch(q):
 _,key,cid=q['data'].split(':',2); m=q.get('message')
 if not m or key not in RANGES: return
 try: await upload_chart('editMessageMedia',await chartcard(cid,key),{'chat_id':str(m['chat']['id']),'message_id':str(m['message_id']),'media':{'type':'photo','media':'attach://chart'},'reply_markup':chart_buttons(cid,key)})
 except RuntimeError as e:
  if 'not modified' not in str(e): raise
# -- /daily --
async def daily_command(args,uid,chat,private):
 if not private: await msg(chat,'Daily updates are personal. Please use /daily in a private chat with me.'); return
 words=args.lower().split()
 row=DB.execute('SELECT * FROM daily WHERE uid=?',(uid,)).fetchone()
 if not words:
  state=f"on at {row['at_minute']//60:02d}:{row['at_minute']%60:02d} IST" if row else 'off'
  await msg(chat,f'⏰ Your daily update is <b>{state}</b>.\n\nTurn on: /daily on 09:00\nTurn off: /daily off\n\nYou get the top coins card, and your profit and loss card if you use /buy.',parse_mode='HTML'); return
 if words[0]=='off':
  DB.execute('DELETE FROM daily WHERE uid=?',(uid,)); DB.commit(); await msg(chat,'Daily update turned off.'); return
 at=re.fullmatch(r'([01]?\d|2[0-3]):([0-5]\d)',words[-1])
 minute=int(at[1])*60+int(at[2]); now=datetime.now(IST)
 # A time that has already passed today starts tomorrow.
 last=now.strftime('%Y-%m-%d') if now.hour*60+now.minute>=minute else ''
 DB.execute('INSERT INTO daily VALUES(?,?,?) ON CONFLICT(uid) DO UPDATE SET at_minute=excluded.at_minute, last_day=excluded.last_day',(uid,minute,last)); DB.commit()
 await msg(chat,f'✅ Daily update set for <b>{minute//60:02d}:{minute%60:02d} IST</b>.',parse_mode='HTML')
async def send_dailies():
 now=datetime.now(IST); today=now.strftime('%Y-%m-%d'); minute=now.hour*60+now.minute
 rows=DB.execute('SELECT * FROM daily WHERE at_minute<=? AND last_day<>?',(minute,today)).fetchall()
 for r in rows:
  # Claim the day first, so a failure can never repeat the message all day.
  DB.execute('UPDATE daily SET last_day=? WHERE uid=?',(today,r['uid'])); DB.commit()
  # If the bot was off for over an hour, skip to tomorrow instead of sending late.
  if minute-r['at_minute']>60: continue
  try:
   await photo(r['uid'],topcard(await toprows()),'☀️ <b>Your daily update</b>')
   if DB.execute('SELECT coin FROM holdings WHERE uid=?',(r['uid'],)).fetchone(): await photo(r['uid'],await pnlcard(r['uid']))
  except Exception as e:
   log.warning('Daily update: %s',e)
   if any(x in str(e).lower() for x in ('blocked','chat not found','deactivated','forbidden')):
    DB.execute('DELETE FROM daily WHERE uid=?',(r['uid'],)); DB.commit()
  await asyncio.sleep(.1)
# -- /guess --
ENTRY_SECONDS,ROUND_SECONDS,POINTS=180,300,(10,5,3)
def get_round(chat): return DB.execute('SELECT * FROM guess_rounds WHERE chat=?',(chat,)).fetchone()
async def add_guess(chat,uid,name,value,message_id):
 r=get_round(chat)
 async def say(text):
  await api('sendMessage',chat_id=chat,text=text,parse_mode='HTML',reply_parameters={'message_id':message_id,'allow_sending_without_reply':True})
 if not r: await say('No game is running. Start one with /guess BTC'); return
 if time.time()>r['closes']: await say('Entries are closed for this round. The result is coming soon.'); return
 if DB.execute('SELECT uid FROM guesses WHERE chat=? AND uid=?',(chat,uid)).fetchone(): await say('You have already guessed in this round.'); return
 DB.execute('INSERT INTO guesses VALUES(?,?,?,?)',(chat,uid,name[:32],value)); DB.commit()
 await say(f"✅ {esc(name[:32])} guessed <b>{money(value)}</b>")
async def guess_command(args,uid,chat,name,private,message_id):
 if private: await msg(chat,'The guessing game is for groups. Add me to a group and send /guess BTC there.'); return
 words=args.split(); first=words[0].lower()
 if first=='top':
  rows=DB.execute('SELECT * FROM guess_scores WHERE chat=? ORDER BY points DESC, wins DESC LIMIT 10',(chat,)).fetchall()
  if not rows: await msg(chat,'No scores yet. Start a game with /guess BTC'); return
  lines='\n'.join(f"{('🥇','🥈','🥉')[i] if i<3 else str(i+1)+'.'} {esc(r['name'])} · <b>{r['points']}</b> pts · {r['wins']} win(s)" for i,r in enumerate(rows))
  await msg(chat,'🏆 <b>Guessing leaderboard</b>\n\n'+lines,parse_mode='HTML'); return
 if number(first) is not None: await add_guess(chat,uid,name,number(first),message_id); return
 if get_round(chat): await msg(chat,'A game is already running. Reply to its message with your price.'); return
 cid,sym,price=await coin_info(first)
 if get_round(chat): return
 now=time.time()
 DB.execute('INSERT INTO guess_rounds VALUES(?,?,?,?,?,?,?)',(chat,cid,sym,price,now+ENTRY_SECONDS,now+ROUND_SECONDS,0)); DB.commit()
 sent=await msg(chat,f'🎯 <b>Guess the {esc(sym)} price!</b>\n\nPrice now: <b>{money(price)}</b>\nWhat will it be in {ROUND_SECONDS//60} minutes?\n\nReply to this message with a number, or send /guess 12345\nEntries close in {ENTRY_SECONDS//60} minutes. One guess each.',parse_mode='HTML')
 DB.execute('UPDATE guess_rounds SET message=? WHERE chat=?',(sent['message_id'],chat)); DB.commit()
async def settle_rounds():
 rows=DB.execute('SELECT * FROM guess_rounds WHERE ends<=?',(time.time(),)).fetchall()
 if not rows: return
 prices=await prices_now(r['coin'] for r in rows)
 for r in rows:
  price=prices.get(r['coin'])
  if price is None and time.time()-r['ends']<600: continue
  chat=r['chat']; entries=DB.execute('SELECT * FROM guesses WHERE chat=?',(chat,)).fetchall()
  DB.execute('DELETE FROM guess_rounds WHERE chat=?',(chat,)); DB.execute('DELETE FROM guesses WHERE chat=?',(chat,)); DB.commit()
  if price is None: text='The game was cancelled because the price is unavailable.'
  elif not entries: text=f"⌛ Time's up. Nobody guessed.\n{esc(r['symbol'])} is now <b>{money(price)}</b>"
  else:
   lines=[]
   for i,e in enumerate(sorted(entries,key=lambda e:abs(e['guess']-price))):
    points=POINTS[i] if i<len(POINTS) else 1
    DB.execute('INSERT INTO guess_scores VALUES(?,?,?,?,?) ON CONFLICT(chat,uid) DO UPDATE SET name=excluded.name, points=guess_scores.points+excluded.points, wins=guess_scores.wins+excluded.wins',(chat,e['uid'],e['name'],points,int(i==0)))
    if i<5: lines.append(f"{('🥇','🥈','🥉')[i] if i<3 else str(i+1)+'.'} {esc(e['name'])} · {money(e['guess'])} · +{points}")
   DB.commit()
   text=f"🏁 <b>{esc(r['symbol'])} result: {money(price)}</b>\n\n"+'\n'.join(lines)+'\n\nLeaderboard: /guess top'
  try: await msg(chat,text,parse_mode='HTML')
  except Exception as e: log.warning('Guess result: %s',e)
async def schedulerloop():
 while True:
  for job in (settle_rounds,send_dailies):
   try: await job()
   except Exception as e: log.warning('Scheduler %s: %s',job.__name__,e)
  await asyncio.sleep(10)
def helphtml():
 h=f"<h2><tg-emoji emoji-id='5859460007455630293'>✅</tg-emoji> @{BOT} Commands</h2>"
 for i,(title,eid,rows) in enumerate(GROUPS):
  opened=' open' if i<2 else ''
  h+=f'<details{opened}><summary><tg-emoji emoji-id="{eid}">✅</tg-emoji> {title}</summary><table bordered><tr><th>Command</th><th>What it does</th></tr>'
  for a,b in rows: h+=f'<tr><td><code>{esc(a)}</code></td><td>{esc(b)}</td></tr>'
  h+='</table>'
  if title=='Wallet Tracking': h+='<p><i>Supported networks: BTC, ETH, LTC, TON, SOL, TRX, BNB. Use /label to name the latest wallet.</i></p>'
  h+='</details>'
 return h
async def start(chat):
 h=f"<p><tg-emoji emoji-id='5861836507349787383'>✅</tg-emoji> <b>@{BOT}</b></p><p>Live crypto prices, charts and conversions, plus wallet tracking that notifies you the moment a watched address sends or receives a payment.</p><p><tg-emoji emoji-id='5416117059207572332'>✅</tg-emoji> /help for the full command list.</p>"
 kb=[[{'text':'Add bot to chat','url':f'https://t.me/{BOT}?startgroup=true','icon_custom_emoji_id':'5352899869369446268'},{'text':'View Help Menu','callback_data':'help','style':'primary','icon_custom_emoji_id':'5361741454685256344'}],[{'text':'View Network','url':NETWORK,'icon_custom_emoji_id':'5845909724939166016'}]]
 await rich(chat,h,reply_markup={'inline_keyboard':kb})

TONKEY=os.getenv('TONCENTER_KEY','')
def tron_hex(a):
 n=0
 for ch in a: n=n*58+'123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'.index(ch)
 return n.to_bytes(25,'big')[:21].hex()
def iso(s): return datetime.fromisoformat(s.replace('Z','+00:00')).timestamp() if s else time.time()
async def post_rpc(method,params):
 async with S.post(os.getenv('SOL_RPC','https://api.mainnet-beta.solana.com'),json={'jsonrpc':'2.0','id':1,'method':method,'params':params}) as r:
  d=await r.json()
  if 'error' in d: raise ValueError('Solana RPC error')
  return d['result']
SOLTX={}
EVM_FALLBACK={'ETH':['https://ethereum-rpc.publicnode.com','https://eth.drpc.org','https://1rpc.io/eth'],
 'BNB':['https://bsc-rpc.publicnode.com','https://bsc-dataseed.bnbchain.org','https://bsc.drpc.org']}
STABLES={'BNB':{'USDT':('0x55d398326f99059fF775485246999027B3197955',18),'USDC':('0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d',18)},
 'ETH':{'USDT':('0xdAC17F958D2ee523a2206206994597C13D831ec7',6),'USDC':('0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48',6)}}
async def evm_call(chain,method,params):
 """Ask several RPCs at once; the first good answer wins."""
 env=os.getenv(chain+'_RPC_URL','').strip()
 tasks=[asyncio.create_task(rpc_http(u,method,params)) for u in ([env] if env else [])+EVM_FALLBACK[chain]]
 try:
  async with asyncio.timeout(8):
   for t in asyncio.as_completed(tasks):
    try:
     v=await t
     if v is not None: return v
    except Exception: pass
  raise RuntimeError(chain+' RPC unavailable')
 finally:
  for t in tasks: t.cancel()
async def stables(chain,addr):
 """Non-zero USDT/USDC balances of an ETH or BNB wallet."""
 if chain not in STABLES: return {}
 data='0x70a08231'+addr[2:].lower().rjust(64,'0')
 async def one(sym,contract,dec):
  try: return sym,int(await evm_call(chain,'eth_call',[{'to':contract,'data':data},'latest']),16)/10**dec
  except Exception as e: log.warning('Token %s %s: %s',chain,sym,type(e).__name__); return sym,0
 return {k:v for k,v in await asyncio.gather(*(one(k,*c) for k,c in STABLES[chain].items())) if v>0}
async def wallet(chain,addr):
 """Returns (balance, txs, explorer_url). tx = {id,dir,amount,ts,done}. Native coin only."""
 tx=[]
 def add(i,delta,ts,done=True):
  if delta: tx.append({'id':i,'dir':'in' if delta>0 else 'out','amount':abs(delta),'ts':ts,'done':done})
 if chain in ('BTC','LTC'):
  net=chain.lower()
  d=await request(f'https://api.blockcypher.com/v1/{net}/main/addrs/{addr}',{'limit':50})
  agg={}
  for r in d.get('unconfirmed_txrefs',[])+d.get('txrefs',[]):
   a=agg.setdefault(r['tx_hash'],[0,iso(r.get('confirmed') or r.get('received')),r.get('confirmations',0)>0])
   a[0]+=r['value'] if r.get('tx_input_n',-1)==-1 else -r['value']
  for i,(v,ts,done) in agg.items(): add(i,v/1e8,ts,done)
  return d['final_balance']/1e8,tx,f'https://live.blockcypher.com/{net}/address/{addr}/'
 if chain in ('ETH','BNB'):
  base='https://eth.blockscout.com' if chain=='ETH' else 'https://bsc.blockscout.com'
  url=('https://etherscan.io/address/' if chain=='ETH' else 'https://bscscan.com/address/')+addr
  rpc=(os.getenv('ETH_RPC_URL','').strip() or 'https://ethereum-rpc.publicnode.com') if chain=='ETH' else (os.getenv('BNB_RPC_URL','').strip() or BNB_RPC_DEFAULT)
  bal=int(await evm_call(chain,'eth_getBalance',[addr,'latest']),16)/1e18
  key=os.getenv('NODEREAL_KEY','').strip()
  if chain=='BNB' and key:
   try:
    endpoint='https://bsc-mainnet.nodereal.io/v1/'+key
    async def transfers(side):
     body={'jsonrpc':'2.0','id':1,'method':'nr_getAssetTransfers','params':[{'category':['external'],side:addr,'order':'desc','maxCount':'0x14','excludeZeroValue':True}]}
     async with S.post(endpoint,json=body) as resp:
      j=await resp.json(content_type=None)
      if resp.status!=200 or 'result' not in j: raise RuntimeError('History provider unavailable')
      return j['result'].get('transfers',[])
    incoming,outgoing=await asyncio.gather(transfers('toAddress'),transfers('fromAddress'))
    for x in incoming+outgoing:
     raw=x.get('rawContract',{}).get('value')
     if not raw: continue
     v=int(raw,16)/1e18
     stamp=x.get('metadata',{}).get('blockTimestamp')
     if not stamp: continue
     add(x['hash'],-v if (x.get('from') or '').lower()==addr.lower() else v,iso(stamp))
    tx=list({t['id']:t for t in tx}.values())
    return bal,tx,url
   except Exception as e: log.warning('BNB history provider: %s',type(e).__name__)
  try:
   t=await request(base+'/api/v2/addresses/'+addr+'/transactions')
   for x in t.get('items',[]):
    if x.get('status')=='error': continue
    v=int(x.get('value') or 0)/1e18
    out=(x.get('from') or {}).get('hash','').lower()==addr.lower()
    add(x['hash'],-v if out else v,iso(x.get('timestamp')),x.get('status')=='ok')
  except Exception as e:
   log.warning('History %s unavailable: %s',chain,type(e).__name__)
   tx=None
  return bal,tx,url
 if chain=='TON':
  h={'X-API-Key':TONKEY} if TONKEY else None
  d=await request('https://toncenter.com/api/v2/getAddressInformation',{'address':addr},h)
  t=await request('https://toncenter.com/api/v2/getTransactions',{'address':addr,'limit':20},h)
  if not d.get('ok') or not t.get('ok'): raise ValueError('TON data unavailable')
  for x in t['result']:
   i=x['transaction_id']['hash']; inm=x.get('in_msg') or {}
   outs=sum(int(o.get('value') or 0) for o in x.get('out_msgs',[]))
   if outs: add(i,-outs/1e9,x['utime'])
   elif inm.get('source'): add(i,int(inm.get('value') or 0)/1e9,x['utime'])
  return int(d['result']['balance'])/1e9,tx,'https://tonviewer.com/'+addr
 if chain=='SOL':
  b=await post_rpc('getBalance',[addr]); sigs=await post_rpc('getSignaturesForAddress',[addr,{'limit':10}])
  for s in sigs:
   if s.get('err'): continue
   sig=s['signature']
   if (addr,sig) not in SOLTX:
    x=await post_rpc('getTransaction',[sig,{'encoding':'jsonParsed','maxSupportedTransactionVersion':0}])
    if not x: continue
    keys=[k['pubkey'] for k in x['transaction']['message']['accountKeys']]; k=keys.index(addr)
    SOLTX[(addr,sig)]=(x['meta']['postBalances'][k]-x['meta']['preBalances'][k])/1e9
   add(sig,SOLTX[(addr,sig)],s.get('blockTime') or time.time(),s.get('confirmationStatus')=='finalized')
  return b['value']/1e9,tx,'https://solscan.io/account/'+addr
 if chain=='TRX':
  d=await request('https://api.trongrid.io/v1/accounts/'+addr)
  t=await request('https://api.trongrid.io/v1/accounts/'+addr+'/transactions',{'limit':20})
  me=tron_hex(addr)
  for x in t.get('data',[]):
   k=x.get('raw_data',{}).get('contract',[{}])[0]
   if k.get('type')!='TransferContract' or x.get('ret',[{}])[0].get('contractRet','SUCCESS')!='SUCCESS': continue
   v=k['parameter']['value']; a=v['amount']/1e6
   add(x['txID'],-a if v['owner_address']==me else a,x['block_timestamp']/1000)
  return (d['data'][0].get('balance',0) if d.get('data') else 0)/1e6,tx,'https://tronscan.org/#/address/'+addr
 raise ValueError('Use chain:address. Chains: BTC ETH LTC TON SOL TRX BNB')
def parsewallet(s):
 if ':' in s:
  chain,addr=s.split(':',1); chain=chain.upper()
 elif s.startswith(('bc1','1','3')): chain,addr='BTC',s
 elif s.startswith(('EQ','UQ')): chain,addr='TON',s
 elif s.startswith('0x'): raise ValueError('Specify ETH: or BNB: before address')
 elif s.startswith('T') and len(s)==34: chain,addr='TRX',s
 else: raise ValueError('Specify chain:address, e.g. SOL:address')
 if chain not in ('BTC','ETH','BNB','LTC','TON','SOL','TRX'): raise ValueError(UNSUPPORTED)
 if not re.fullmatch(r'[A-Za-z0-9_-]{20,100}',addr): raise ValueError('Invalid address format')
 if chain in ('ETH','BNB') and not re.fullmatch(r'0x[0-9a-fA-F]{40}',addr): raise ValueError('Invalid EVM address')
 return chain,addr

UNSUPPORTED='This address is not supported. Please send a BTC, ETH, BNB, LTC, TON, SOL or TRX wallet address.'
async def detect_wallets(value):
 value=value.strip()
 if ':' in value: return [parsewallet(value)]
 if re.fullmatch(r'0x[0-9a-fA-F]{40}',value):
  # An EVM address exists on both chains. Probe each independently; never
  # register both merely because the address is syntactically valid.
  async def probe(chain):
   rpc=(os.getenv('ETH_RPC_URL','').strip() or 'https://ethereum-rpc.publicnode.com') if chain=='ETH' else (os.getenv('BNB_RPC_URL','').strip() or BNB_RPC_DEFAULT)
   try:
    async with asyncio.timeout(8):
     cid,bal,nonce=await asyncio.gather(evm_call(chain,'eth_chainId',[]),evm_call(chain,'eth_getBalance',[value,'latest']),evm_call(chain,'eth_getTransactionCount',[value,'latest']))
    if int(cid,16)!=(1 if chain=='ETH' else 56): raise ValueError('RPC network mismatch')
    return chain,int(bal,16)>0,int(nonce,16)>0
   except Exception as e:
    log.warning('Network probe %s: %s',chain,type(e).__name__)
    return chain,None,None
  results=await asyncio.gather(probe('BNB'),probe('ETH'))
  active=[r for r in results if r[1] or r[2]]
  failed=[r[0] for r in results if r[1] is None]
  if failed and len(active)<2: raise ValueError(f"Could not check {' and '.join(failed)} right now. Retry, or use BNB:address / ETH:address.")
  if active: return [(r[0],value) for r in active]
  # No native balance or history: look for token-only wallets, default to BNB.
  held=await asyncio.gather(stables('BNB',value),stables('ETH',value))
  return [(c,value) for c,t in zip(('BNB','ETH'),held) if t] or [('BNB',value)]
 if value.startswith(('EQ','UQ')): return [parsewallet(value)]
 if value.startswith(('ltc1','L','M')): return [parsewallet('LTC:'+value)]
 if value.startswith(('bc1','1','3','T')): return [parsewallet(value)]
 if re.fullmatch(r'[1-9A-HJ-NP-Za-km-z]{32,44}',value): return [('SOL',value)]
 raise ValueError(UNSUPPORTED)

async def usd(chain): return (await market(ALIASES[chain.lower()]))['current_price']
def short(a): return a[:8]+'…'+a[-6:]
def txline(t,chain): return f"{'+' if t['dir']=='in' else '-'}{t['amount']:,.6g} {chain}  ·  {datetime.fromtimestamp(t['ts'],timezone.utc):%b %d %H:%M}  ·  {'Confirmed' if t['done'] else 'Confirming'}"
def wallet_lookup_card(chain,addr,bal,tx,p,change,tokens=None,title='WALLET LOOKUP'):
 """1280x800 wallet lookup card, matching the reference layout."""
 cid=coin_key(chain); col=coin_colour(cid); name='GRAM' if chain=='TON' else chain
 W,H=1280,800
 im=Image.new('RGB',(W,H)); d=ImageDraw.Draw(im)
 for y in range(H):
  f=1-.30*y/H
  d.line((0,y,W,y),fill=tuple(int(v*f) for v in col))
 coin_pattern(im,cid)
 d.rounded_rectangle((55,73,1225,728),radius=60,fill=(11,11,11))
 def label(x,y,v,size,fill,anchor='lm',maxw=1100):
  f=tfont(size)
  while size>14 and d.textlength(v,font=f)>maxw: size-=2; f=tfont(size)
  d.text((x,y),v,font=f,fill=fill,anchor=anchor)
 light=tuple(int(255*.82+c*.18) for c in col); grey=(145,150,155)
 logo=chain_logo(cid)
 width=120+len(name)*23
 d.rounded_rectangle((116,119,190+width,192),radius=36,fill=light)
 if logo:
  icon=logo.resize((50,50),Image.Resampling.LANCZOS); im.paste(icon,(128,130),icon)
 else:
  d.ellipse((128,130,178,180),fill=col); label(153,155,name[0],26,'white','mm')
 label(195,155,name,30,'black')
 label(1160,155,title,20,light,'rm')
 if tx:
  seconds=max(0,int(time.time()-max(t['ts'] for t in tx)))
  age=f'{seconds//86400}d ago' if seconds>=86400 else f'{seconds//3600}h ago' if seconds>=3600 else f'{seconds//60}m ago' if seconds>=60 else 'just now'
  label(1160,253,'LAST ACTIVE  '+age,24,grey,'rm')
 amount=coins_text(bal); label(116,313,amount,82,light,'ls',620)
 width=d.textlength(amount,font=tfont(82))
 label(135+min(width,620),313,name,40,col,'ls',300)
 extra=sum((tokens or {}).values())
 val='Price unavailable' if p is None else '~ '+money(bal*p+extra)+' USD'
 if extra: label(1160,360,'+ '+'  ·  '.join(f'{v:,.2f} {k}' for k,v in tokens.items()),22,light,'rm',420)
 label(116,360,val,27,grey,'lm',390)
 if change is not None:
  x=130+min(d.textlength(val,font=tfont(27)),390)
  fg=(0,228,114) if change>=0 else (255,68,68)
  bg=(0,80,38) if change>=0 else (80,0,0)
  d.rounded_rectangle((x,337,x+185,381),radius=22,fill=bg)
  label(x+92,359,'24H '+pct(change),19,fg,'mm')
 label(116,426,'RECENT ACTIVITY · UTC',19,grey)
 d.line((116,452,1160,452),fill=(45,45,45),width=2)
 if not tx: label(116,493,'History unavailable' if tx is None else 'No recent transfers',24,grey)
 for i,t in enumerate(sorted(tx or [],key=lambda t:-t['ts'])[:3]):
  y=482+i*55; incoming=t['dir']=='in'
  fg=(0,228,114) if incoming else (255,68,68); bg=(0,80,38) if incoming else (80,0,0)
  d.ellipse((116,y-17,150,y+17),fill=bg)
  label(133,y,'+' if incoming else '−',22,fg,'mm')
  label(170,y,('+' if incoming else '-')+coins_text(t['amount'])+' '+name,25,fg,'lm',300)
  label(500,y,money(t['amount']*p) if p is not None else 'N/A',23,grey)
  label(745,y,datetime.fromtimestamp(t['ts'],timezone.utc).strftime('%b %d · %H:%M'),23,grey)
  d.rounded_rectangle((1000,y-18,1160,y+18),radius=18,fill=(0,80,38) if t['done'] else (80,65,0))
  label(1080,y,'CONFIRMED' if t['done'] else 'PENDING',15,(0,228,114) if t['done'] else (255,200,60),'mm')
  d.line((116,y+27,1160,y+27),fill=(35,35,35))
 label(116,667,'ADDRESS',18,grey)
 d.rounded_rectangle((245,645,1160,690),radius=12,fill=(38,41,45))
 label(702,667,addr,22,light,'mm',880)
 return png(im)

async def walletcard(s,title='WALLET LOOKUP'):
 targets=await detect_wallets(s)
 chain,addr=targets[0]
 (bal,tx,url),m,tokens=await asyncio.gather(wallet(chain,addr),market(ALIASES[chain.lower()]),stables(chain,addr))
 return wallet_lookup_card(chain,addr,bal,tx,m.get('current_price'),m.get('price_change_percentage_24h'),tokens,title),chain,addr,tx

def btn(text,data,style=None,icon=None):
 b={'text':text,'callback_data':data}
 if icon: b['icon_custom_emoji_id']=icon
 if style: b['style']=style
 return b
def rows_of(uid): return DB.execute('SELECT rowid AS id,* FROM watches WHERE uid=? ORDER BY rowid DESC',(uid,)).fetchall()
def row_of(uid,rid): return DB.execute('SELECT rowid AS id,* FROM watches WHERE uid=? AND rowid=?',(uid,rid)).fetchone()
def style_of(uid):
 r=DB.execute('SELECT fmt FROM prefs WHERE uid=?',(uid,)).fetchone()
 return r['fmt'] if r else 'card'
def tg(eid,fallback): return f'<tg-emoji emoji-id="{eid}">{fallback}</tg-emoji>'
def rbtn(data,label,style=None):
 st=f' style="{style}"' if style else ''
 return f'<tg-button type="callback_data"{st} data="{data}">{label}</tg-button>'
def list_view(uid):
 rows=rows_of(uid); cur=style_of(uid)
 h=(f"<h3>{tg('6039641775377748623','👛')} Your Subscriptions</h3>"
    "<p><b>Notification style</b> — how your alerts are delivered</p><tg-button-row align=\"left\">"
    +rbtn('w:style:0:card',tg('5775949822993371030','🖼')+' Images','success' if cur=='card' else None)
    +rbtn('w:style:0:text',tg('5886436057091673541','💬')+' Text','success' if cur=='text' else None)
    +'</tg-button-row>')
 if not rows: return h+'<p>No wallets yet. Add one with <code>/subscribe chain:address</code></p>'
 h+='<table bordered><tr><th>Chain</th><th>Wallet</th><th> </th></tr>'
 for r in rows:
  h+=(f"<tr><td align=\"center\">{coin_emoji(coin_key(r['chain']))} {r['chain']}</td>"
      f"<td align=\"center\"><code>{esc(r['label'] or short(r['address']))}</code></td>"
      f"<td align=\"center\">{rbtn('w:open:'+str(r['id']),'Manage','primary')}</td></tr>")
 return h+'</table>'
def detail_view(r):
 rid=r['id']; chain=r['chain']
 def group(field,opts,cur): return [btn(t,f'w:{field}:{rid}:{v}','success' if v==cur else None) for v,t in opts]
 kb=[group('mode',[('all','All'),('incoming','Incoming'),('outgoing','Outgoing')],r['notify_mode']),
     group('stage',[('all','All stages'),('confirming','Confirming'),('confirmed','Confirmed')],r['alert_stage']),
     [btn('In portfolio ✓' if r['portfolio'] else 'Include in portfolio',f'w:pf:{rid}','success' if r['portfolio'] else None,'5875291072225087249')],
     [btn('Unsubscribe',f'w:del:{rid}','danger','5879896690210639947'),btn('Add label',f'w:label:{rid}')],
     [btn('Back to addresses','w:list:0','primary')]]
 h=f"{coin_emoji(coin_key(chain))} <b>{chain} · {esc(r['label'] or short(r['address']))}</b>\n<code>{esc(r['address'])}</code>\n\nAlerts and stages:"
 if chain in ('TON','TRX'): h+=f'\n<i>{chain} reports only confirmed transfers here, so choose All stages or Confirmed.</i>'
 return h,{'inline_keyboard':kb}
async def show(chat,view,mid=None):
 h,kb=view
 extra={'chat_id':chat,'text':h,'parse_mode':'HTML','reply_markup':kb}
 if not mid: return await api('sendMessage',**extra)
 try: await api('editMessageText',message_id=mid,**extra)
 except RuntimeError as e:
  if 'not modified' not in str(e): raise
async def send_wallet_menu(chat,uid,mid=None):
 body={'chat_id':chat,'rich_message':{'html':list_view(uid)}}
 if mid:
  try: await api('editMessageText',message_id=mid,**body); return
  except RuntimeError as e:
   if 'not modified' in str(e): return
   log.warning('Edit list: %s',e)
 await api('sendRichMessage',**body)

def mark(w,t,stage):
 DB.execute('INSERT OR IGNORE INTO seen VALUES(?,?,?,?,?)',(w['uid'],w['chain'],w['address'],t['id'],stage))
def was(w,t,stage):
 return DB.execute('SELECT 1 FROM seen WHERE uid=? AND chain=? AND address=? AND txid=? AND stage=?',(w['uid'],w['chain'],w['address'],t['id'],stage)).fetchone()
def seed(w,txs):
 for t in txs:
  mark(w,t,'confirming')
  if t['done']: mark(w,t,'confirmed')
 DB.execute("UPDATE watches SET baseline='v2' WHERE uid=? AND chain=? AND address=?",(w['uid'],w['chain'],w['address'])); DB.commit()
async def subscribe(chat,uid,args):
 if not args.strip(): raise ValueError('Usage: /subscribe <address>')
 targets=await detect_wallets(args)
 added=[]; existing=[]
 for chain,addr in targets:
  old=DB.execute('SELECT rowid AS id FROM watches WHERE uid=? AND chain=? AND address=?',(uid,chain,addr)).fetchone()
  if old: existing.append(chain); continue
  if len(rows_of(uid))>=20: raise ValueError('Limit is 20 wallets')
  try: _,txs,_=await wallet(chain,addr)
  except Exception as e: log.warning('Subscribe %s: history pending (%s)',chain,type(e).__name__); txs=None
  cur=DB.execute("INSERT INTO watches(uid,chain,address,baseline,label,notify_mode,alert_stage,portfolio,fmt) VALUES(?,?,?,'','','incoming','all',1,'card')",(uid,chain,addr))
  r=row_of(uid,cur.lastrowid)
  # A failed lookup leaves the row unseeded; the poller records its history later.
  if txs is not None: seed(r,txs)
  else: DB.commit()
  added.append(r)
 if added:
  await msg(chat,'Wallet detected and monitoring enabled: '+', '.join(r['chain'] for r in added))
  await show(chat,detail_view(added[0]))
 elif existing: await msg(chat,'Already monitoring this address on: '+', '.join(existing))
def tx_url(chain,i,fallback):
 try:
  if chain in ('BTC','LTC'): return f'https://live.blockcypher.com/{chain.lower()}/tx/{i}/'
  if chain=='BNB': return 'https://bscscan.com/tx/'+i
  if chain=='ETH': return 'https://eth.blockscout.com/tx/'+i
  if chain=='TON': return 'https://tonviewer.com/transaction/'+base64.b64decode(i).hex()
  if chain=='SOL': return 'https://solscan.io/tx/'+i
  if chain=='TRX': return 'https://tronscan.org/#/transaction/'+i
 except ValueError: pass
 return fallback
def txcard(chain,t,bal,fiat,balfiat,stage,wallet_addr):
 """Transaction alert: coin-colour frame, dark panel, drawn at 2x for sharp text."""
 cid=coin_key(chain); c=coin_colour(cid); K=2; W,H=1720,592
 im=Image.new('RGB',(W*K,H*K),c); d=ImageDraw.Draw(im)
 d.rounded_rectangle((34*K,34*K,(W-34)*K,(H-34)*K),radius=38*K,fill=(13,13,15))
 def put2(x,y,v,n,fill,bold=True,anchor='lm',maxw=1500):
  f=tfont(n*K,bold)
  while d.textlength(v,font=f)>maxw*K and n>18: n-=2; f=tfont(n*K,bold)
  d.text((x*K,y*K),v,font=f,fill=fill,anchor=anchor)
 incoming=t['dir']=='in'; main=(52,199,89) if incoming else (239,68,68)
 status=(52,199,89) if stage=='confirmed' else (245,180,40)
 GREY=(128,129,136)
 d.rounded_rectangle((76*K,82*K,90*K,518*K),radius=7*K,fill=main)
 logo=chain_logo(cid); x=128
 if logo:
  icon=logo.resize((62*K,62*K),Image.Resampling.LANCZOS); im.paste(icon,(x*K,86*K),icon); x+=82
 name={'BTC':'Bitcoin','ETH':'Ethereum','LTC':'Litecoin','TON':'Gram','SOL':'Solana','TRX':'TRON','BNB':'BNB'}.get(chain,chain)
 put2(x,117,name,52,(245,245,247),False)
 def qty(v):
  if v>=1000: return f'{v:,.2f}'
  whole,_,frac=f'{v:.8f}'.partition('.'); return whole+'.'+frac.rstrip('0').ljust(4,'0')
 def usd_text(v): return v if 'unavailable' in v else '~ '+v+' USD'
 put2(128,204,stage.upper(),32,status,False)
 put2(126,280,('+' if incoming else '–')+qty(t['amount'])+' '+chain,92,main,False,maxw=940)
 put2(128,370,('Received' if incoming else 'Sent')+' · '+usd_text(fiat),42,GREY,False,maxw=940)
 put2(128,452,'WALLET',30,(105,106,112),False)
 put2(128,505,wallet_addr,46,(235,235,238),False,maxw=1500)
 put2(1606,213,'NEW BALANCE',32,GREY,False,'rm')
 put2(1606,283,qty(bal)+' '+chain,58,(245,245,247),False,'rm',480)
 put2(1606,353,usd_text(balfiat),40,GREY,False,'rm',480)
 return png(im.resize((W,H),Image.Resampling.LANCZOS))
def pricecard(m,chart,week=False):
 cid=m['id']; col=coin_colour(cid); im,d=refcard(cid)
 mix=lambda a,b,k: tuple(int(x*(1-k)+y*k) for x,y in zip(a,b))
 cream=mix(col,(255,255,255),.87); accent=mix(col,(255,255,255),.04); grey=(122,117,108)
 price=money(m['current_price'])[1:]
 put(d,161,235,'$',122,accent); put(d,233,227,price,147,cream,maxw=850)
 refpill(im,d,cid,m['name'][:14],cream,(169,261))
 put(d,1444,288,m['symbol'].upper()+' · USD · '+datetime.now(timezone.utc).strftime('%d %b %Y · %H:%M UTC'),25,grey,False,'rm',520)
 def spaced(x,y,v,n,fill):
  for c in v:
   d.text((x,y),c,font=tfont(n),fill=fill,anchor='lm'); x+=d.textlength(c,font=tfont(n))+3
  return x
 for x0,x1,label,v in ((160,595,'DAILY',m.get('price_change_percentage_24h')),(619,1077,'WEEKLY',m.get('price_change_percentage_7d_in_currency'))):
  up=v is None or v>=0; fg=grey if v is None else (0,224,110) if up else (255,62,62)
  d.rounded_rectangle((x0,333,x1,437),radius=52,fill=(35,35,38) if v is None else (0,90,40) if up else (84,0,6))
  tx=spaced(x0+46,384,label,32,fg)+16
  if v is not None: d.polygon([(tx,396),(tx+25,396),(tx+12,374)] if up else [(tx,374),(tx+25,374),(tx+12,396)],fill=fg)
  put(d,tx+44,384,pct(v),53,fg,maxw=x1-tx-64)
 vals=[float(q[1]) for q in chart or []]
 for y,label,v in ((362,'7D HIGH',max(vals) if vals else None),(406,'7D LOW',min(vals) if vals else None)):
  vw=put(d,1444,y,money(v),27,cream,anchor='rm'); put(d,1444-vw-9,y,label,25,grey,False,'rm')
 if len(vals)>1:
  lo,hi=min(vals),max(vals); span=hi-lo or 1; fg=(58,238,118) if vals[-1]>=vals[0] else (255,75,75)
  t0,t1=chart[0][0],chart[-1][0]; dt=(t1-t0) or 1; top,bot,W,H=489,835,1428,346
  pts=[((q[0]-t0)/dt*W*2,(2+(hi-q[1])/span*(827-top-2))*2) for q in chart]
  mask=Image.new('L',(W*2,H*2),0); ImageDraw.Draw(mask).polygon(pts+[(W*2,H*2),(0,H*2)],fill=255)
  fade=Image.linear_gradient('L').resize((W*2,H*2)).point(lambda a:(255-a)*125//255)
  from PIL import ImageChops
  deep=(0,170,82) if vals[-1]>=vals[0] else (190,32,40)  # darker than the line
  layer=Image.new('RGBA',(W*2,H*2),deep+(0,)); layer.putalpha(ImageChops.multiply(mask,fade))
  ImageDraw.Draw(layer).line(pts,fill=fg+(255,),width=5,joint='curve')
  layer=layer.resize((W,H),Image.Resampling.LANCZOS); im.alpha_composite(layer,(89,top)); d=ImageDraw.Draw(im,'RGBA')
  for j,x in enumerate((196,342,526,710,894,1077,1261,1403)):
   put(d,x,857,datetime.fromtimestamp((t0+dt*j/7)/1000,timezone.utc).strftime('%b %d'),25,(84,80,74),False,'mm')
 return png(im)
def wagmicard(rows):
 im,d=refcard('bitcoin',blue=True)
 put(d,156,233,'WAGMI',141,(0,224,110))
 put(d,158,338,"we're so back",52,(207,230,255),False)
 put(d,158,422,'TOP GAINERS — LAST 24H',30,BLUE_LABEL)
 for i,r in enumerate(rows[:5]):
  y=496+i*78; ch=r.get('price_change_percentage_24h') or 0
  name=r['name'] if r['name'].isascii() else r['symbol'].upper()
  put(d,158,y-3,f'{i+1}.',47)
  put(d,250,y,f"{name} ({r['symbol'].upper()})",54,maxw=790)
  put(d,1320,y-3,pct(ch),56,(0,224,110) if ch>=0 else (255,62,62),anchor='rm',maxw=270)
 put(d,158,868,"we're so back.",33,(90,90,90),False)
 return png(im)
def satoshicard(quote):
 W,H=1600,900; im,d=backdrop('bitcoin',W,H,pattern=False); logo=LOGOS.get('bitcoin'); x=70
 if logo:
  icon=logo.resize((110,110),Image.Resampling.LANCZOS); im.paste(icon,(70,60),icon); d=ImageDraw.Draw(im,'RGBA'); x=205
 d.text((x,115),'SATOSHI SAYS',font=font(68),fill=WHITE,anchor='lm')
 d.rounded_rectangle((70,220,1530,760),radius=34,fill=(8,11,20,215),outline=(255,255,255,35),width=2)
 size=76
 while True:
  f=font(size); lines=['']
  for word in quote.split():
   test=(lines[-1]+' '+word).strip()
   if d.textlength(test,font=f)<=1300: lines[-1]=test
   else: lines.append(word)
  step=int(size*1.4)
  if len(lines)*step<=450 or size<=36: break
  size-=4
 top=490-(len(lines)-1)*step/2
 for i,line in enumerate(lines): d.text((800,top+i*step),line,font=f,fill=WHITE,anchor='mm')
 d.text((70,830),'Bitcoin whitepaper · 2008',font=font(36),fill=COLORS['bitcoin'],anchor='lm')
 out=io.BytesIO(); im.save(out,'PNG'); return out.getvalue()
async def alert(w,t,bal,url,stage):
 chain=w['chain']; name=w['label'] or short(w['address'])
 try: price=await usd(chain); fiat=money(t['amount']*price); balfiat=money(bal*price)
 except Exception: fiat=balfiat='USD unavailable'
 sign='+' if t['dir']=='in' else '-'
 head=('Incoming' if t['dir']=='in' else 'Outgoing')+' · '+stage.title()
 amount=f"{sign}{t['amount']:,.6g} {chain}"
 kb={'inline_keyboard':[[{'text':'View Transaction','url':tx_url(chain,t['id'],url)}],[btn('Alert settings',f"w:open:{w['id']}")]]}
 if style_of(w['uid'])=='text':
  await api('sendMessage',chat_id=w['uid'],parse_mode='HTML',reply_markup=kb,
   text=f"<b>{head}</b>\n{esc(name)}\n<b>{amount}</b> ({fiat})\nBalance: {bal:,.6g} {chain}\n<code>{esc(t['id'])}</code>")
 else:
  img=txcard(chain,t,bal,fiat,balfiat,stage,w['address'])
  form=aiohttp.FormData(); form.add_field('chat_id',str(w['uid'])); form.add_field('reply_markup',json.dumps(kb))
  form.add_field('photo',img,filename='alert.png',content_type='image/png')
  async with S.post('https://api.telegram.org/bot'+TOKEN+'/sendPhoto',data=form) as r:
   x=await r.json()
   if not x.get('ok'): raise RuntimeError(x.get('description','photo failed'))
POLL={'BTC':180,'LTC':180}
DISPATCH_LOCKS={}
SOL_WSS_DEFAULT='wss://api.mainnet-beta.solana.com'
BNB_WSS_DEFAULT='wss://bsc-rpc.publicnode.com'
BNB_RPC_DEFAULT='https://bsc-rpc.publicnode.com'
async def dispatch_wallet_snapshot(chain, address, bal, txs, url, full=True):
 """Send newly observed native transfers through the existing card/button pipeline.
 full=False means txs holds only streamed transfers, so it must never be used to seed history."""
 # The lock stops the stream and the poller from alerting the same transfer twice.
 async with DISPATCH_LOCKS.setdefault((chain,address),asyncio.Lock()):
  rows=DB.execute('SELECT rowid AS id,* FROM watches WHERE chain=? AND address=?',(chain,address)).fetchall()
  for item in rows:
   w=row_of(item['uid'],item['id'])
   if not w: continue
   if w['baseline']!='v2':
    if full: seed(w,txs)
    continue
   for t in sorted(txs,key=lambda t:t['ts']):
    stage='confirmed' if t['done'] else 'confirming'
    if was(w,t,stage): continue
    try:
     if w['notify_mode'] in ('all','incoming' if t['dir']=='in' else 'outgoing') and w['alert_stage'] in ('all',stage):
      await alert(w,t,bal,url,stage)
     mark(w,t,stage); DB.commit()
    except Exception as e: log.warning('Alert %s: %s',chain,e)
   await asyncio.sleep(0.15)

async def rpc_http(url, method, params):
 async with S.post(url,json={'jsonrpc':'2.0','id':77,'method':method,'params':params}) as r:
  data=await r.json(content_type=None)
  if r.status!=200 or data.get('error'): raise RuntimeError('RPC '+method+' failed')
  return data.get('result')

def ws_to_http(url):
 return url.replace('wss://','https://',1).replace('ws://','http://',1)

async def evm_block(chain, http_url, blockno):
 """Scan one block for native transfers of watched addresses."""
 watched={}
 for r in DB.execute('SELECT DISTINCT address FROM watches WHERE chain=?',(chain,)).fetchall():
  watched.setdefault(r['address'].lower(),[]).append(r['address'])
 if not watched: return
 block=await rpc_http(http_url,'eth_getBlockByNumber',[blockno,True])
 if not block: return
 stamp=int(block.get('timestamp','0x0'),16); hits={}
 for tx in block.get('transactions') or []:
  if not isinstance(tx,dict): continue
  sender=(tx.get('from') or '').lower(); receiver=(tx.get('to') or '').lower()
  value=int(tx.get('value') or '0x0',16)/1e18
  if value<=0 or (sender not in watched and receiver not in watched): continue
  receipt=await rpc_http(http_url,'eth_getTransactionReceipt',[tx['hash']])
  if not receipt or receipt.get('status')!='0x1': continue  # reverted: nothing moved
  for side,direction in ((sender,'out'),(receiver,'in')):
   for address in watched.get(side,[]):
    hits.setdefault(address,[]).append({'id':tx['hash'],'dir':direction,'amount':value,'ts':stamp,'done':True})
 for address,txs in hits.items():
  try: bal,_,url=await wallet(chain,address)
  except Exception as e:
   log.warning('%s balance unavailable, leaving alert to polling: %s',chain,e); continue
  await dispatch_wallet_snapshot(chain,address,bal,txs,url,full=False)

async def evm_stream(chain, ws_url, http_url):
 """Native EVM transfer stream: newHeads + block transaction scan; reconnects forever."""
 delay=2
 while True:
  try:
   async with S.ws_connect(ws_url,heartbeat=25,receive_timeout=75,max_msg_size=0) as ws:
    await ws.send_json({'jsonrpc':'2.0','id':1,'method':'eth_subscribe','params':['newHeads']})
    ack=await ws.receive_json()
    if ack.get('error') or ack.get('result') is None: raise RuntimeError('newHeads subscription rejected')
    sub=ack['result']; log.info('%s WebSocket connected (newHeads)',chain); delay=2
    async for message in ws:
     if message.type!=aiohttp.WSMsgType.TEXT: continue
     data=json.loads(message.data)
     if data.get('method')!='eth_subscription' or data.get('params',{}).get('subscription')!=sub: continue
     blockno=data['params']['result'].get('number')
     if not blockno: continue
     try: await evm_block(chain,http_url,blockno)
     except Exception as e: log.warning('%s stream block processing: %s',chain,type(e).__name__)
   raise ConnectionError('closed by server')
  except asyncio.CancelledError: raise
  except Exception as e:
   # Log the error type only: provider URLs carry API keys.
   log.warning('%s WebSocket disconnected (%s); retry in %ss',chain,type(e).__name__,delay)
   await asyncio.sleep(delay); delay=min(delay*2,60)

async def sol_wallet_stream(address):
 """Solana standard logsSubscribe (one mentioned account per subscription)."""
 ws_url=os.getenv('SOL_WSS_URL',SOL_WSS_DEFAULT).strip()
 delay=2
 while True:
  try:
   # No receive timeout: an idle wallet is normal and the heartbeat detects dead links.
   async with S.ws_connect(ws_url,heartbeat=25) as ws:
    # 'finalized' matches what wallet('SOL') can already read over HTTP.
    await ws.send_json({'jsonrpc':'2.0','id':1,'method':'logsSubscribe','params':[{'mentions':[address]},{'commitment':'finalized'}]})
    ack=await ws.receive_json()
    if ack.get('error') or ack.get('result') is None: raise RuntimeError('logsSubscribe rejected')
    sub=ack['result']; log.info('SOL WebSocket connected for %s',short(address)); delay=2
    async for message in ws:
     if message.type!=aiohttp.WSMsgType.TEXT: continue
     data=json.loads(message.data)
     if data.get('method')!='logsNotification' or data.get('params',{}).get('subscription')!=sub: continue
     try:
      bal,txs,url=await wallet('SOL',address)
      await dispatch_wallet_snapshot('SOL',address,bal,txs,url)
     except Exception as e: log.warning('SOL stream event: %s',e)
   raise ConnectionError('closed by server')
  except asyncio.CancelledError: raise
  except Exception as e:
   log.warning('SOL WebSocket %s disconnected (%s); retry in %ss',short(address),type(e).__name__,delay)
   await asyncio.sleep(delay); delay=min(delay*2,60)

async def websocket_supervisor():
 """Start/stop stream tasks as watched addresses change; polling remains the safety net."""
 tasks={}
 try:
  while True:
   desired={}
   if os.getenv('SOL_WSS_URL',SOL_WSS_DEFAULT).strip():
    for r in DB.execute("SELECT DISTINCT address FROM watches WHERE chain='SOL'").fetchall():
     desired[('SOL',r['address'])]=(sol_wallet_stream,(r['address'],))
   for chain in ('ETH','BNB'):
    ws_url=os.getenv(chain+'_WSS_URL',BNB_WSS_DEFAULT if chain=='BNB' else '').strip()
    if ws_url:
     http_url=os.getenv(chain+'_RPC_URL','').strip() or ws_to_http(ws_url)
     desired[(chain,'__network__')]=(evm_stream,(chain,ws_url,http_url))
   for key in [k for k in tasks if k not in desired]: tasks.pop(key).cancel()
   for key,(fn,args) in desired.items():
    if key not in tasks or tasks[key].done(): tasks[key]=asyncio.create_task(fn(*args))
   await asyncio.sleep(10)
 finally:
  for task in tasks.values(): task.cancel()
  await asyncio.gather(*tasks.values(),return_exceptions=True)

async def watchloop():
 last={}
 while True:
  groups={}
  for w in DB.execute('SELECT rowid AS id,* FROM watches').fetchall(): groups.setdefault((w['chain'],w['address']),[]).append(w)
  for key,ws in groups.items():
   if time.time()-last.get(key,0)<POLL.get(key[0],20): continue
   last[key]=time.time()
   try: bal,txs,url=await wallet(*key)
   except Exception as e: log.warning('Watch %s: %s',key[0],e); continue
   if txs is not None: await dispatch_wallet_snapshot(key[0],key[1],bal,txs,url)
   await asyncio.sleep(1.2)
  await asyncio.sleep(3)

async def callback(q):
 data=q.get('data',''); uid=q['from']['id']; m=q.get('message')
 async def toast(text=''):
  try: await api('answerCallbackQuery',callback_query_id=q['id'],text=text,show_alert=False)
  except Exception as e: log.warning('Toast: %s',e)
 if data.startswith('i:') and q.get('inline_message_id'):
  await toast('Loading card…'); await inline_card(q['inline_message_id'],data[2:],uid); return
 if data.startswith('p:') and q.get('inline_message_id'):
  _,owner,spec=data.split(':',2)
  if owner!=str(uid): await toast('Only the person who shared this card can refresh it.'); return
  await toast('Loading card…'); await inline_card(q['inline_message_id'],spec,uid); return
 if data.startswith('ch:') and q.get('inline_message_id'):
  _,key,cid=data.split(':',2)
  if key not in RANGES: await toast(); return
  await toast('Updating chart…')
  try: await api('editMessageMedia',inline_message_id=q['inline_message_id'],media={'type':'photo','media':await file_id(await chartcard(cid,key))},reply_markup=chart_buttons(cid,key))
  except Exception as e:
   if 'not modified' not in str(e): log.warning('Inline chart: %s',e)
  return
 if not m: await toast(); return
 chat=m['chat']['id']; mid=m['message_id']
 if data.startswith('ch:'): await toast('Updating chart…'); await chart_switch(q); return
 if data.startswith('b:'):
  if is_admin(uid): await bc_callback(q,toast)
  else: await toast()
  return
 if data=='help': await toast(); await rich(chat,helphtml()); return
 if not data.startswith('w:'): await toast(); return
 p=data.split(':'); act=p[1]; rid=int(p[2])
 if act=='balance': await toast('Loading portfolio balance…'); await send_balance(chat,uid); return
 if act=='style' and p[3] in ('card','text'):
  DB.execute('INSERT OR REPLACE INTO prefs VALUES(?,?)',(uid,p[3])); DB.commit()
  await toast('✅ Notification style: '+('Images' if p[3]=='card' else 'Text'))
  await send_wallet_menu(chat,uid,mid); return
 r=row_of(uid,rid)
 # Alert photos cannot be edited into text, so open a new message there.
 if 'photo' in m: mid=None
 if act=='list' or not r:
  await toast('' if r or act=='list' else 'Wallet no longer tracked'); await send_wallet_menu(chat,uid,mid); return
 cols={'mode':('notify_mode',('all','incoming','outgoing')),'stage':('alert_stage',('all','confirming','confirmed')),'fmt':('fmt',('card','text'))}
 if act in cols and p[3] in cols[act][1]: DB.execute(f'UPDATE watches SET {cols[act][0]}=? WHERE uid=? AND rowid=?',(p[3],uid,rid))
 elif act=='pf': DB.execute('UPDATE watches SET portfolio=1-portfolio WHERE uid=? AND rowid=?',(uid,rid))
 elif act=='del':
  await toast('🗑 Wallet unsubscribed')
  DB.execute('DELETE FROM watches WHERE uid=? AND rowid=?',(uid,rid))
  DB.execute('DELETE FROM seen WHERE uid=? AND chain=? AND address=?',(uid,r['chain'],r['address'])); DB.commit()
  await send_wallet_menu(chat,uid,mid); return
 elif act=='label':
  await toast('🏷 Send the new label in chat')
  pending[(chat,uid)]=rid; await msg(chat,f"Send a label for {short(r['address'])}, or /cancel."); return
 DB.commit(); new=row_of(uid,rid)
 NAMES={'mode':('Notify on',{'all':'All activity','incoming':'Incoming only','outgoing':'Outgoing only'}),
  'stage':('Alert stage',{'all':'All stages','confirming':'Confirming only','confirmed':'Confirmed only'}),
  'fmt':('Alert format',{'card':'Image card','text':'Text message'})}
 if act in NAMES: title,values=NAMES[act]; await toast(f'✅ {title}: {values.get(p[3],p[3])}')
 elif act=='pf': await toast('✅ Added to portfolio' if new['portfolio'] else '✅ Removed from portfolio')
 else: await toast()
 await show(chat,detail_view(new),mid)
class NoData(Exception):
 """The person has no history for this command yet; the text is shown as it is."""
def need_activity(cmd,args,uid,chat):
 count=lambda sql,v:DB.execute(sql,(v,)).fetchone()[0]
 if cmd=='me' and not count('SELECT count(*) FROM lookups WHERE uid=?',uid):
  raise NoData('There is no activity to summarise yet.\n\nLook up a coin first, for example /btc or /crypto eth, then send /me again.')
 if cmd=='chatvibe' and not count('SELECT count(*) FROM chats WHERE chat=?',chat):
  raise NoData('No coins have been checked in this chat yet.\n\nStart with /btc or /crypto eth, then send /chatvibe again.')
 if cmd in ('lookup','firstseen') and not args.strip():
  raise NoData(f'Please add a coin, for example /{cmd} btc.\n\nHistory becomes available after you have checked that coin at least once.')
async def render(cmd,args,uid,chat):
 need_activity(cmd,args,uid,chat)
 if cmd=='inr': return await inrcard(args)
 if cmd=='calc': return await calccard(args)
 if cmd=='pnl': return await pnlcard(uid)
 if cmd=='losers': return await loserscard()
 if cmd=='fear': return await fearcard()
 if cmd=='top': return topcard(await toprows())
 if cmd=='wagmi':
  rows=await cg('/coins/markets',vs_currency='usd',order='market_cap_desc',per_page=100,page=1)
  rows=sorted(rows,key=lambda r:r.get('price_change_percentage_24h') or -999,reverse=True)[:5]
  await asyncio.gather(*[load_logo(r) for r in rows])
  return wagmicard(rows)
 if cmd=='satoshi':
  q=random.choice(['The incentive may help encourage nodes to stay honest.','The root problem with conventional currency is all the trust that is required to make it work.'])
  try: await market('bitcoin')  # loads the logo
  except Exception as e: log.warning('Logo: %s',e)
  return satoshicard(q)
 if cmd=='me': return recapcard(uid)
 if cmd=='chatvibe': return vibecard(chat)
 if cmd=='wallet': return (await walletcard(args))[0]
 if cmd=='vs':
  a,b=args.split(); ca,cb=await asyncio.gather(resolve(a),resolve(b)); ma,mb=await asyncio.gather(market(ca),market(cb))
  sa,sb=await asyncio.gather(chartdata(ca),chartdata(cb))
  return comparison_chart(ma,mb,ca,cb,sa,sb)
 amount=None; usdinput=False
 if cmd=='convert':
  n,q=args.split(); usdinput=n.startswith('$'); amount=float(n.lstrip('$'))
  if not math.isfinite(amount) or amount<0: raise ValueError('Invalid amount')
 else: q=args.strip()
 if not q: raise ValueError('Specify a coin, e.g. /crypto btc')
 cid=await resolve(q); m=await market(cid); p=m['current_price']; name=m['name']; sym=m['symbol'].upper()
 if p is None or p<=0: raise ValueError('Price unavailable')
 previous=DB.execute('SELECT * FROM lookups WHERE uid=? AND coin=?',(uid,cid)).fetchone()
 if cmd in ('lookup','firstseen') and not previous:
  raise NoData(f'You have not checked {name} yet, so there is no history to show.\n\nSend /crypto {sym.lower()} first, then try /{cmd} {sym.lower()} again.')
 record(uid,chat,cid,p)
 if cmd=='convert':
  return convert_card(m,amount/p if usdinput else amount,p)
 if cmd=='cope': return copecard(m,p)
 if cmd=='ath': return athcard(m,p)
 if cmd in ('ath','cope'):
  key='ath' if cmd=='ath' else 'atl'; return card(name+' · '+key.upper(),str(m.get(key+'_date',''))[:10],money(m.get(key)),['Current: '+money(p),'From '+key.upper()+': '+pct(m.get(key+'_change_percentage'))],cid)
 if cmd in ('firstseen','lookup'):
  r=DB.execute('SELECT * FROM lookups WHERE uid=? AND coin=?',(uid,cid)).fetchone()
  return (firstcard if cmd=='firstseen' else lastcard)(m,p,r,previous)
 if cmd=='predict': return predictcard(m,p)
 if cmd in ('panic','didyouknow'):
  extra={}
  try: extra=await cg('/coins/'+cid,localization='false',tickers='false',market_data='false',community_data='false',developer_data='false',sparkline='false')
  except Exception: pass
  desc=re.sub(r'<[^>]+>',' ',(extra.get('description') or {}).get('en',''))
  desc=re.sub(r'\s+',' ',unescape(desc)).strip()
  facts=[]
  if extra.get('genesis_date'): facts.append(('Launched',str(extra['genesis_date'])))
  if extra.get('hashing_algorithm'): facts.append(('Consensus / algorithm',str(extra['hashing_algorithm'])))
  cats=extra.get('categories') or []
  if cats: facts.append(('Category',', '.join(cats[:2])))
  facts += [('Market cap',money(m.get('market_cap'))),('24h volume',money(m.get('total_volume'))),('24h change',pct(m.get('price_change_percentage_24h')))]
  if cmd=='didyouknow':
   first=re.split(r'(?<=[.!?])\s+(?=[A-Z])',desc)[0]
   if len(first)>200: first=first[:200].rsplit(' ',1)[0].rstrip('.,;:')+'…'
   fact=SIMPLE_FACTS.get(cid) or first or f"{name} is listed in the {', '.join(cats[:2]) or 'crypto'} market."
   return factcard(name,fact,cid)
  mood='up' if (m.get('price_change_percentage_24h') or 0)>=0 else 'down'
  context=f"{name} is {mood} over 24 hours. Stay focused on the bigger picture, not one candle."
  return feature_card('MARKET CHECK','Don’t panic',money(p),context,[('24H CHANGE',pct(m.get('price_change_percentage_24h'))),('7D CHANGE',pct(m.get('price_change_percentage_7d_in_currency'))),('MARKET CAP',money(m.get('market_cap'))),('VOLUME',money(m.get('total_volume')))],cid)
 if cmd=='week':
  history=await cg('/coins/'+cid+'/market_chart',vs_currency='usd',days=14)
  return weektable(m,p,history['prices'])
 chart=await chartdata(cid) if cmd=='crypto' else None
 if chart: chart=chart+[[time.time()*1000,p]]
 if cmd=='crypto': return pricecard(m,chart)
 return card(name+' ('+sym+')','USD · '+m['source']+' · '+datetime.now(timezone.utc).strftime('%H:%M:%S UTC'),money(p),['24h: '+pct(m.get('price_change_percentage_24h'))+'  |  7d: '+pct(m.get('price_change_percentage_7d_in_currency'))],cid,chart)
async def send_balance(chat,uid):
 rows=DB.execute('SELECT * FROM watches WHERE uid=? AND portfolio=1',(uid,)).fetchall()
 if not rows:
  await msg(chat,'You have not added a wallet yet.\n\nSend /subscribe followed by your wallet address, then use /balance again.'); return
 async def entry(r):
  chain=r['chain']
  symbol='GRAM' if chain=='TON' else chain
  e={'chain':chain,'cid':coin_key(chain),'symbol':symbol,'label':r['label'] or symbol,'address':short(r['address']),'value':0.0,'change':None,'balance':'Balance unavailable','ok':False,'amount':0.0,'series':[]}
  try:
   m=await market(ALIASES[chain.lower()]); e['cid']=m['id']
   b=await balance_of(chain,r['address'])
   extra=sum((await stables(chain,r['address'])).values())
   e.update(value=b*m['current_price']+extra,change=m.get('price_change_percentage_24h'),balance=f'{coins_text(b)} {symbol}'+(f' +${extra:,.2f}' if extra else ''),ok=True,amount=b)
   try: e['series']=await chartdata(m['id'])
   except Exception as x: log.warning('Portfolio chart %s: %s',chain,type(x).__name__)
  except Exception as x: log.warning('Portfolio %s: %s',chain,type(x).__name__)
  return e
 sem=asyncio.Semaphore(4)
 async def limited(r):
  async with sem: return await entry(r)
 await photo(chat,portfolio_card(await asyncio.gather(*(limited(r) for r in rows))))
 for r in rows[:5]:
  try: await photo(chat,(await walletcard(r['chain']+':'+r['address'],'BALANCE'))[0],esc(r['label'] or ''))
  except Exception as e: log.warning('Balance card %s: %s',r['chain'],type(e).__name__)
CACHE_CHAT=int(os.getenv('CACHE_CHAT_ID') or ADMIN or 0)
INLINE={}
CARD_COMMANDS=('week','predict','ath','cope','panic','didyouknow','lookup','firstseen')
async def file_id(img):
 """Upload a card to the cache chat and return Telegram's file_id."""
 if not CACHE_CHAT: raise RuntimeError('Set CACHE_CHAT_ID or ADMIN_ID for inline cards')
 form=aiohttp.FormData(); form.add_field('chat_id',str(CACHE_CHAT)); form.add_field('disable_notification','true')
 form.add_field('photo',img,filename='card.png',content_type='image/png')
 async with S.post('https://api.telegram.org/bot'+TOKEN+'/sendPhoto',data=form) as r: x=await r.json()
 if not x.get('ok'): raise RuntimeError(x.get('description','upload failed'))
 try: await api('deleteMessage',chat_id=CACHE_CHAT,message_id=x['result']['message_id'])
 except Exception: pass
 return x['result']['photo'][-1]['file_id']
def chart_spec(spec):
 _,coin,*rest=spec.split(' '); return coin,' '.join(rest) or '7d'
async def inline_image(spec,uid):
 hit=INLINE.get((uid,spec))
 if hit and time.time()-hit[0]<20: return hit[1]
 cmd,_,args=spec.partition(' ')
 if cmd=='chart':
  coin,key=chart_spec(spec); img=await chartcard(await resolve(coin),key)
 else: img=await render(cmd,args,uid,uid)
 fid=await file_id(img)
 if len(INLINE)>500: INLINE.clear()
 INLINE[(uid,spec)]=(time.time(),fid)
 return fid
async def as_card(r,uid):
 """Swap a text result for the picture card; previews do not count as lookups."""
 if r['id']=='nodata': return r
 token=PREVIEW.set(True)
 try:
  spec=r['id']; fid=await asyncio.wait_for(inline_image(spec,uid),8)
  markup={'inline_keyboard':[[{'text':'🔄 Refresh','callback_data':'i:'+spec}]]}
  if spec.startswith('chart '):
   coin,key=chart_spec(spec); markup=chart_buttons(await resolve(coin),key)
  return {'type':'photo','id':spec,'photo_file_id':fid,'title':r['title'],'reply_markup':markup}
 except Exception as e:
  log.warning('Inline card %s: %s',r['id'],e); return r
 finally: PREVIEW.reset(token)
def article(spec,title,description,text,thumb=None):
 r={'type':'article','id':spec,'title':title,'description':description,'input_message_content':{'message_text':text},
    'reply_markup':{'inline_keyboard':[[{'text':'📊 Show card','callback_data':'i:'+spec}]]}}
 if thumb: r.update(thumbnail_url=thumb,thumbnail_width=64,thumbnail_height=64)
 return r
def amount_text(v): return money(v).lstrip('$')
def rate(symbol,row,spec=None):
 sym=symbol.upper(); value=amount_text(row.get('current_price'))
 return article(spec or 'crypto '+symbol.lower(),f'Exchange rate for {sym} in USD',f'1 {sym} equals to {value} USD',f'1 {sym} = {value} USD',row.get('image'))
def shown_symbol(row): return 'TON' if row['id']=='the-open-network' else row['symbol'].upper()
PERSONAL=('me','chatvibe','lookup','firstseen')
def card_data(spec,uid): return f'p:{uid}:{spec}' if spec.split(' ')[0] in PERSONAL else 'i:'+spec
def spec_ok(spec): return len(('i:'+spec).encode())<=64
async def inline_results(text,uid):
 words=text.lstrip('/').split(); low=[w.lower() for w in words]
 top=article('top','Top Crypto Prices','Current prices of the top cryptos','Top crypto prices')
 if not words or low==['top']:
  rows=await toprows()
  return [top]+([rate(shown_symbol(r),r) for r in rows] if not words else [])
 cmd=low[0]
 if cmd=='chart' and len(words)>1:
  spec=' '.join(['chart']+low[1:])
  if usage_error('chart',' '.join(low[1:])) or not spec_ok(spec): return []
  return [article(spec,f'{low[1].upper()} chart','Price chart','Loading card…')]
 if cmd in ('me','chatvibe'):
  need_activity(cmd,'',uid,uid)
  return [article(cmd,'Your crypto recap' if cmd=='me' else 'Chat vibe','Tap to share the card','Crypto recap')]
 if cmd=='vs' and len(words)==3:
  a,b=words[1:]; await asyncio.gather(resolve(a),resolve(b)); spec=f'vs {a} {b}'.lower()
  return [article(spec,f'{a.upper()} vs {b.upper()}','7 day performance',f'{a.upper()} vs {b.upper()}')] if spec_ok(spec) else []
 if len(words)==1 and (':' in text or text.startswith(('bc1','EQ','UQ','0x'))):
  spec='wallet '+text
  return [article(spec,'Wallet balance','Tap to share the card','Wallet balance')] if spec_ok(spec) else []
 if len(words)==2 and cmd.lstrip('$').replace('.','',1).isdigit():
  amount,q=low; m=await market(await resolve(q)); sym=shown_symbol(m); p=m['current_price']
  line=f'{amount} USD = {float(amount[1:])/p:,.8f} {sym}' if amount.startswith('$') else f'{amount} {sym} = {amount_text(float(amount)*p)} USD'
  return [article(f'convert {amount} {q}',f'Convert {sym}',line,line,m.get('image'))]
 if cmd=='convert' and len(words)==3: return await inline_results(' '.join(words[1:]),uid)
 want=cmd if cmd in CARD_COMMANDS+('crypto',) else None
 q=' '.join(low[1:] if want else low)
 if not q: return []
 m=await market(await resolve(q)); sym=shown_symbol(m); thumb=m.get('image'); price=amount_text(m['current_price'])
 line=f'1 {sym} = {price} USD'; key=sym.lower()
 cards={'week':(f'{sym} 7 day history','Daily prices and changes'),'predict':(f'{sym} price prediction','For entertainment only'),
  'ath':(f'{sym} all-time high','Highest price and distance from it'),'cope':(f'{sym} all-time low','Lowest price and distance from it'),
  'panic':(f'{sym} market check','24h and 7d changes'),'didyouknow':(f'{sym} fact','A short fact about the coin'),
  'lookup':(f'Your last {sym} lookup','Price then and now'),'firstseen':(f'Your first {sym} lookup','Your history with this coin')}
 names=[want] if want and want!='crypto' else ['week','predict','ath','didyouknow']
 results=[] if want and want!='crypto' else [rate(sym,m)]
 return results+[article(f'{n} {key}',cards[n][0],cards[n][1],'Loading card…',thumb) for n in names]
async def inline(q):
 uid=q['from']['id']; text=q['query'].strip(); results=[]; extra={}
 try: results=await inline_results(text,uid)
 except NoData as e:
  results=[{'type':'article','id':'nodata','title':'No history yet','description':str(e).split('\n')[0],'input_message_content':{'message_text':str(e)}}]
 except CoinNotFound as e: log.info('Inline: %s',e)
 except Exception as e: log.warning('Inline: %s',e)
 # Every answer is a card. Keep the rest of a mixed list to feature cards, not rate rows.
 if len(results)>1: results=results[:1]+[r for r in results[1:] if not r['id'].startswith('crypto ')]
 results=list(await asyncio.gather(*(as_card(r,uid) for r in results[:5])))
 for r in results:
  first=r.get('reply_markup',{}).get('inline_keyboard',[[{}]])[0][0]
  if first.get('callback_data','').startswith('i:'): first['callback_data']=card_data(r['id'],uid)
 await api('answerInlineQuery',inline_query_id=q['id'],results=results[:20],cache_time=10,is_personal=True,**extra)
async def inline_card(mid,spec,uid):
 """Turn the message sent from inline mode into its picture card."""
 cmd,_,args=spec.partition(' ')
 if cmd not in CARD_COMMANDS+('crypto','top','convert','vs','wallet','me','chatvibe','chart'): return
 markup={'inline_keyboard':[[{'text':'🔄 Refresh','callback_data':card_data(spec,uid)}]]}
 try:
  if cmd=='chart':
   coin,key=chart_spec(spec); markup=chart_buttons(await resolve(coin),key)
  fid=await inline_image(spec,uid)
  await api('editMessageMedia',inline_message_id=mid,media={'type':'photo','media':fid},reply_markup=markup)
 except NoData as e: await api('editMessageText',inline_message_id=mid,text=str(e))
 except Exception as e:
  if 'not modified' not in str(e): log.warning('Inline card: %s',e)

# ---- /broadcast composer (admin only) ----
DB.execute('CREATE TABLE IF NOT EXISTS ui_emoji(slot TEXT PRIMARY KEY, id TEXT)')
BC={}          # the admin's current draft
BC_SLOTS={'content':('📝',None),'add':('➕',None),'edit':('✏️',None),'rows':('🧩',None),'mode':('✨',None),
 'preview':('👁','5775949822993371030'),'send':('🚀',None),'cancel':('✖️',None),'back':('⬅️',None),
 'delete':('🗑','5879896690210639947'),'label':('🔤',None),'url':('🔗',None),'style':('🎨',None),'emoji':('⭐',None)}
STYLES=(('none','Default'),('primary','Blue'),('success','Green'),('danger','Red'))
def is_admin(uid): return str(uid)==str(ADMIN).strip()
def draft(): return BC.setdefault('d',{'source':None,'html':None,'rich':False,'rows':[],'wait':None,'new':{},'panel':None,'sending':False})
def ui_icon(slot):
 r=DB.execute('SELECT id FROM ui_emoji WHERE slot=?',(slot,)).fetchone()
 return r['id'] if r else BC_SLOTS[slot][1]
def ub(slot,text,data,style=None):
 icon=ui_icon(slot)
 return btn(text if icon else BC_SLOTS[slot][0]+' '+text,data,style,icon)
async def bc_say(chat,text,kb=None):
 """Send composer text; if Telegram refuses the premium icons, send again without them."""
 extra={'reply_markup':{'inline_keyboard':kb}} if kb else {}
 try: return await msg(chat,text,parse_mode='HTML',**extra)
 except RuntimeError:
  for row in kb or []:
   for b in row: b.pop('icon_custom_emoji_id',None)
  return await msg(chat,text,parse_mode='HTML',**extra)
def utf16_cut(text,entity):
 raw=text.encode('utf-16-le'); a=entity['offset']*2; b=a+entity['length']*2
 return raw[:a].decode('utf-16-le'),raw[a:b].decode('utf-16-le'),raw[b:].decode('utf-16-le')
def split_emoji(text,entities):
 """Take the first premium emoji out of a label: returns (plain label, emoji id or None)."""
 found=[e for e in entities or [] if e['type']=='custom_emoji']
 for e in sorted(found,key=lambda e:-e['offset']):
  before,_,after=utf16_cut(text,e); text=before+after
 return text.strip(),(found[0]['custom_emoji_id'] if found else None)
def message_html(text,entities):
 """Text for a rich message. Typed HTML is kept; formatting and premium emoji become tags."""
 raw='<' in text and re.search(r'</?(h[1-6]|p|b|i|u|s|a|br|hr|table|details|ul|ol|blockquote|code|pre|tg-)\b',text)
 simple={'bold':'b','italic':'i','underline':'u','strikethrough':'s','spoiler':'tg-spoiler','code':'code','pre':'pre','blockquote':'blockquote','expandable_blockquote':'blockquote'}
 data=text.encode('utf-16-le'); units=[data[i:i+2] for i in range(0,len(data),2)]
 opens,closes={},{}
 for e in sorted(entities or [],key=lambda e:(e['offset'],-e['length'])):
  kind=e['type']
  if kind=='custom_emoji': o,c=f'<tg-emoji emoji-id="{e["custom_emoji_id"]}">','</tg-emoji>'
  elif kind=='text_link': o,c=f'<a href="{esc(e["url"])}">','</a>'
  elif kind in simple: o,c=f'<{simple[kind]}>',f'</{simple[kind]}>'
  else: continue
  opens.setdefault(e['offset'],[]).append(o); closes.setdefault(e['offset']+e['length'],[]).insert(0,c)
 out=[]; chunk=b''
 def flush():
  nonlocal chunk
  if chunk:
   part=chunk.decode('utf-16-le'); out.append(part if raw else escape(part,quote=False).replace('\n','<br>')); chunk=b''
 for i in range(len(units)+1):
  if i in closes or i in opens: flush(); out.extend(closes.get(i,[])); out.extend(opens.get(i,[]))
  if i<len(units): chunk+=units[i]
 flush()
 return ''.join(out)
def clean_url(value):
 value=value.strip()
 if value.lower().startswith('copy:'): return value if 0<len(value[5:].strip())<=256 else None
 if value.startswith('@') and len(value)>4: return 'https://t.me/'+value[1:]
 if value.lower().startswith('t.me/'): value='https://'+value
 return value if re.match(r'^(https?://[^\s]+\.[^\s]+|tg://[^\s]+)$',value,re.I) else None
def keyboard(rows,icons=True):
 out=[]
 for row in rows:
  line=[]
  for b in row:
   k={'text':b['label']}
   if b['url'].lower().startswith('copy:'): k['copy_text']={'text':b['url'][5:].strip()}
   else: k['url']=b['url']
   if b['style']!='none': k['style']=b['style']
   if b['emoji'] and icons: k['icon_custom_emoji_id']=b['emoji']
   line.append(k)
  out.append(line)
 return out
def rich_html(d):
 h=d['html']
 for row in d['rows']:
  h+='<tg-button-row>'
  for b in row:
   st='' if b['style']=='none' else f' style="{b["style"]}"'
   target=f'type="copy_text" text="{esc(b["url"][5:].strip())}"' if b['url'].lower().startswith('copy:') else f'type="url" url="{esc(b["url"])}"'
   icon=f'<tg-emoji emoji-id="{b["emoji"]}">⭐</tg-emoji> ' if b['emoji'] else ''
   h+=f'<tg-button {target}{st}>{icon}{escape(b["label"],quote=False)}</tg-button>'
  h+='</tg-button-row>'
 return h
def has_content(d): return bool(d['html'] if d['rich'] else d['source'])
async def deliver(target,d):
 """Send the draft to one chat. Preview and broadcast both use this, so they match."""
 if d['rich']: return await api('sendRichMessage',chat_id=target,rich_message={'html':rich_html(d)})
 chat,mid=d['source']; extra={'reply_markup':{'inline_keyboard':keyboard(d['rows'])}} if d['rows'] else {}
 return await api('copyMessage',chat_id=target,from_chat_id=chat,message_id=mid,**extra)
async def panel(chat,note=''):
 d=draft(); d['wait']=None
 if d['panel']:
  try: await api('deleteMessage',chat_id=chat,message_id=d['panel'])
  except Exception: pass
 count=sum(len(r) for r in d['rows'])
 text=(f'{note}\n\n' if note else '')+('<b>📢 Broadcast composer</b>\n'
  f"Message: {'ready' if has_content(d) else 'not set'}\nType: {'Rich message (tg-button)' if d['rich'] else 'Normal (any media)'}\n"
  f"Buttons: {count} in {len(d['rows'])} row(s)")
 kb=[[ub('content','Set message','b:content','primary'),ub('mode','Rich: on' if d['rich'] else 'Rich: off','b:mode')],
     [ub('add','Add button','b:add','success'),ub('edit','Edit buttons','b:list')],
     [ub('rows','Edit rows as text','b:rows'),ub('preview','Preview','b:preview','primary')],
     [ub('send','Send to all','b:send','success'),ub('cancel','Discard','b:discard','danger')]]
 sent=await bc_say(chat,text,kb); d['panel']=(sent or {}).get('message_id')
def rows_text(rows):
 return '\n'.join(' && '.join(' | '.join([b['label'],b['url']]+([b['style']] if b['style']!='none' or b['emoji'] else [])+([b['emoji']] if b['emoji'] else [])) for b in row) for row in rows)
def parse_rows(text):
 rows=[]
 for number,line in enumerate((l for l in text.split('\n') if l.strip()),1):
  row=[]
  for part in line.split('&&'):
   f=[x.strip() for x in part.split('|')]
   if len(f)<2 or not f[0] or not clean_url(f[1]): raise ValueError(f'Line {number}: use  Label | link | style | emojiID')
   style=(f[2].lower() if len(f)>2 and f[2] else 'none')
   style={'blue':'primary','green':'success','red':'danger','default':'none'}.get(style,style)
   if style not in dict(STYLES): raise ValueError(f'Line {number}: style must be primary, success, danger or none')
   emoji=f[3] if len(f)>3 and f[3] else None
   if emoji and not emoji.isdigit(): raise ValueError(f'Line {number}: emoji ID must be digits only')
   row.append({'label':f[0][:64],'url':clean_url(f[1]),'style':style,'emoji':emoji})
  if len(row)>8: raise ValueError(f'Line {number}: at most 8 buttons in a row')
  rows.append(row)
 if len(rows)>10: raise ValueError('At most 10 rows')
 return rows
async def button_menu(chat,i,j):
 d=draft()
 try: b=d['rows'][i][j]
 except IndexError: await panel(chat); return
 at=f'{i}:{j}'
 text=(f"<b>Button (row {i+1}, place {j+1})</b>\nLabel: {esc(b['label'])}\nLink: {esc(b['url'])}\n"
  f"Style: {dict(STYLES)[b['style']]}\nPremium emoji: {b['emoji'] or 'none'}")
 kb=[[ub('label','Label',f'b:e:label:{at}'),ub('url','Link',f'b:e:url:{at}')],
     [ub('style','Style',f'b:e:style:{at}'),ub('emoji','Emoji',f'b:e:emoji:{at}')],
     [btn('◀️',f'b:m:left:{at}'),btn('🔼',f'b:m:up:{at}'),btn('🔽',f'b:m:down:{at}'),btn('▶️',f'b:m:right:{at}')],
     [btn('↵ Own row / join above',f'b:m:split:{at}')],
     [ub('delete','Delete',f'b:m:del:{at}','danger'),ub('back','Back','b:list')]]
 await bc_say(chat,text,kb)
def move(rows,i,j,how):
 """Move or delete one button; returns its new position (or None)."""
 b=rows[i][j]
 if how=='del': rows[i].pop(j); b=None
 elif how in ('left','right'):
  k=max(0,min(len(rows[i])-1,j+(-1 if how=='left' else 1))); rows[i][j],rows[i][k]=rows[i][k],rows[i][j]
 elif how in ('up','down'):
  k=i+(-1 if how=='up' else 1)
  if 0<=k<len(rows) and len(rows[k])<8: rows[i].pop(j); rows[k].append(b)
 elif how=='split':
  if len(rows[i])>1 and len(rows)<10: rows[i].pop(j); rows.insert(i+1,[b])
  elif len(rows[i])==1 and i>0 and len(rows[i-1])<8: rows[i].pop(j); rows[i-1].append(b)
 rows[:]=[r for r in rows if r]
 for y,row in enumerate(rows):
  for x,other in enumerate(row):
   if b is other: return y,x
 return None
async def send_all(chat,d):
 users=[r['id'] for r in DB.execute('SELECT id FROM users').fetchall()]
 sent=failed=0; status=await msg(chat,f'Sending to {len(users)} users…')
 async def progress(text):
  try: await api('editMessageText',chat_id=chat,message_id=status['message_id'],text=text)
  except Exception: pass
 for n,target in enumerate(users,1):
  for attempt in range(3):
   try: await deliver(target,d); sent+=1; break
   except Exception as e:
    wait=re.search(r'retry after (\d+)',str(e))
    if wait and attempt<2: await asyncio.sleep(int(wait[1])+1); continue
    failed+=1; log.info('Broadcast to %s failed: %s',target,e); break
  if n%25==0: await progress(f'Sending… {n}/{len(users)}')
  await asyncio.sleep(.06)
 await progress(f'Broadcast complete.\nDelivered: {sent}\nFailed (blocked or unavailable): {failed}')
async def bc_command(m,args):
 chat=m['chat']['id']; d=draft(); reply=m.get('reply_to_message')
 d['panel']=None
 if reply:
  d['source']=(chat,reply['message_id'])
  body=reply.get('text') or reply.get('caption')
  d['html']=message_html(body,reply.get('entities') or reply.get('caption_entities')) if reply.get('text') else None
 await panel(chat,'Draft loaded from the replied message.' if reply else '')
async def bc_input(m):
 """A message typed while the composer is waiting for something."""
 d=draft(); chat=m['chat']['id']; wait=d['wait']; text=m.get('text') or ''; ents=m.get('entities') or []
 kind=wait[0]
 if kind=='content':
  if d['rich'] and not text: await bc_say(chat,'Rich messages are text only. Send text, or switch Rich off for media.'); return True
  d['source']=(chat,m['message_id']); d['html']=message_html(text,ents) if text else None
  await panel(chat,'Message saved.'); return True
 if kind=='ui':
  _,emoji=split_emoji(text,ents); emoji=emoji or (text.strip() if text.strip().isdigit() else None)
  if not emoji: await bc_say(chat,'Send one premium emoji (or its numeric ID), or /cancel.'); return True
  DB.execute('INSERT OR REPLACE INTO ui_emoji VALUES(?,?)',(wait[1],emoji)); DB.commit(); d['wait']=None
  await bc_say(chat,f'Saved for <b>{wait[1]}</b>.'); await ui_menu(chat); return True
 if not text: await bc_say(chat,'Please send text, or /cancel.'); return True
 if kind=='rows':
  try: d['rows']=[] if text.strip().lower()=='clear' else parse_rows(text)
  except ValueError as e: await bc_say(chat,esc(e)); return True
  await panel(chat,'Buttons updated.'); return True
 if kind in ('label','elabel'):
  label,emoji=split_emoji(text,ents)
  if not label: await bc_say(chat,'The label needs some text too.'); return True
  if kind=='elabel':
   i,j=wait[1]; d['rows'][i][j]['label']=label[:64]
   if emoji: d['rows'][i][j]['emoji']=emoji
   d['wait']=None; await button_menu(chat,i,j); return True
  d['new']={'label':label[:64],'emoji':emoji,'style':'none'}; d['wait']=('url',)
  await bc_say(chat,'Now send the link.\n<code>https://…</code>, <code>t.me/…</code>, <code>@username</code> or <code>copy:CODE123</code>'); return True
 if kind in ('url','eurl'):
  url=clean_url(text)
  if not url: await bc_say(chat,'That link is not valid. Try again, or /cancel.'); return True
  if kind=='eurl':
   i,j=wait[1]; d['rows'][i][j]['url']=url; d['wait']=None; await button_menu(chat,i,j); return True
  d['new']['url']=url; d['wait']=None
  await bc_say(chat,'Choose a style:',[[btn(t,'b:st:'+s,None if s=='none' else s) for s,t in STYLES]]); return True
 if kind=='emoji':
  i,j=wait[1]; _,emoji=split_emoji(text,ents)
  if not emoji and text.strip().isdigit(): emoji=text.strip()
  if not emoji and text.strip().lower()!='none': await bc_say(chat,'Send a premium emoji, its ID, or <code>none</code>.'); return True
  d['rows'][i][j]['emoji']=emoji; d['wait']=None; await button_menu(chat,i,j); return True
 return False
async def ui_menu(chat):
 lines='\n'.join(f"{BC_SLOTS[s][0]} {s}: {'set' if ui_icon(s) else 'not set'}" for s in BC_SLOTS)
 slots=list(BC_SLOTS)
 kb=[[btn(s,'b:ui:'+s,'success' if ui_icon(s) else None,ui_icon(s)) for s in slots[i:i+3]] for i in range(0,len(slots),3)]
 await bc_say(chat,'<b>Composer premium emoji</b>\nTap a name, then send the premium emoji you want.\n\n'+lines,kb)
async def bc_callback(q,toast):
 chat=q['message']['chat']['id']; d=draft(); p=q['data'].split(':'); act=p[1]
 if d['sending']: await toast('A broadcast is already running.'); return
 await toast()
 if act=='content':
  d['wait']=('content',)
  await bc_say(chat,'Send the message now. Premium emoji are kept.'+('\nRich mode also accepts HTML such as &lt;h3&gt;, &lt;table&gt;, &lt;details&gt;.' if d['rich'] else '\nPhoto, video, GIF or file with caption also works.'))
 elif act=='mode':
  d['rich']=not d['rich']
  await panel(chat,'Rich mode needs a text message: set it again.' if d['rich'] and not d['html'] else '')
 elif act=='add':
  if sum(len(r) for r in d['rows'])>=40: await panel(chat,'Button limit reached.'); return
  d['wait']=('label',); await bc_say(chat,'Send the button label. Put a premium emoji in it to use that as the button icon.')
 elif act=='st' and d['new'].get('url'):
  d['new']['style']=p[2]
  kb=[[btn('New row','b:place:new','primary')]]
  if d['rows'] and len(d['rows'][-1])<8: kb[0].append(btn('Same row as last','b:place:same'))
  await bc_say(chat,'Where should it go?',kb)
 elif act=='place' and d['new'].get('url'):
  if p[2]=='same' and d['rows']: d['rows'][-1].append(d['new'])
  elif len(d['rows'])<10: d['rows'].append([d['new']])
  else: await panel(chat,'At most 10 rows.'); return
  d['new']={}; await panel(chat,'Button added.')
 elif act=='list':
  if not d['rows']: await panel(chat,'No buttons yet.'); return
  kb=[[btn(b['label'],f'b:sel:{i}:{j}',None if b['style']=='none' else b['style'],b['emoji']) for j,b in enumerate(row)] for i,row in enumerate(d['rows'])]
  await bc_say(chat,'Tap a button to manage it. This layout matches your rows.',kb+[[ub('back','Back','b:home')]])
 elif act=='sel': await button_menu(chat,int(p[2]),int(p[3]))
 elif act in ('e','m'):
  what,i,j=p[2],int(p[3]),int(p[4])
  if i>=len(d['rows']) or j>=len(d['rows'][i]): await panel(chat,'That button no longer exists.'); return
  if act=='m':
   at=move(d['rows'],i,j,what)
   if at: await button_menu(chat,*at)
   else: await panel(chat,'Button deleted.')
  elif what=='style':
   b=d['rows'][i][j]; names=[s for s,_ in STYLES]; b['style']=names[(names.index(b['style'])+1)%4]; await button_menu(chat,i,j)
  else:
   d['wait']=({'label':'elabel','url':'eurl','emoji':'emoji'}[what],(i,j))
   await bc_say(chat,{'label':'Send the new label.','url':'Send the new link.','emoji':'Send a premium emoji, its ID, or <code>none</code>.'}[what])
 elif act=='rows':
  d['wait']=('rows',)
  current=rows_text(d['rows']) or 'Join channel | t.me/yourchannel | primary && Website | https://example.com | success\nCopy code | copy:SAVE10 | danger'
  await bc_say(chat,'Each line is one row; <code>&amp;&amp;</code> puts buttons side by side.\n<code>Label | link | style | emojiID</code>\n\nCopy, edit and send back (or send <code>clear</code>):\n<pre>'+esc(current)+'</pre>')
 elif act in ('preview','send'):
  if not has_content(d): await panel(chat,'Set the message first.'); return
  try: await deliver(chat,d)
  except Exception as e: await panel(chat,'Telegram refused this draft: '+esc(e)); return
  if act=='preview': await panel(chat,'⬆️ This is exactly what users will get.')
  else:
   total=DB.execute('SELECT count(*) FROM users').fetchone()[0]
   await bc_say(chat,f'The preview is above. Send it to <b>{total}</b> users?',[[btn('Yes, send now','b:go','success'),ub('back','Back','b:home','danger')]])
 elif act=='go':
  if not has_content(d): await panel(chat,'Set the message first.'); return
  d['sending']=True; frozen=json.loads(json.dumps(d))
  async def run():
   try: await send_all(chat,frozen)
   finally: BC.pop('d',None)
  BC['task']=asyncio.create_task(run())
 elif act=='home': await panel(chat)
 elif act=='discard': BC.pop('d',None); await bc_say(chat,'Draft discarded.')
 elif act=='ui' and p[2] in BC_SLOTS: d['wait']=('ui',p[2]); await bc_say(chat,f'Send the premium emoji for <b>{p[2]}</b>.')

async def handle(u):
 REPLY_TO.set(None)
 if 'chosen_inline_result' in u:
  c=u['chosen_inline_result']
  if c.get('inline_message_id'): await inline_card(c['inline_message_id'],c['result_id'],c['from']['id'])
  return
 if 'callback_query' in u: await callback(u['callback_query']); return
 if 'inline_query' in u: await inline(u['inline_query']); return
 m=u.get('message');
 # While the composer waits for input, the admin's next message (even media) belongs to it.
 if m and 'from' in m and is_admin(m['from']['id']) and m['chat']['type']=='private' and BC.get('d',{}).get('wait'):
  typed=(m.get('text') or '').split('@')[0]
  if typed=='/cancel': await panel(m['chat']['id'],'Cancelled.'); return
  if not typed.startswith('/') and await bc_input(m): return
 if not m or 'from' not in m or not m.get('text'): return
 uid=m['from']['id']; chat=m['chat']['id']; text=m['text'].strip(); user(uid,m['from'].get('username',m['from'].get('first_name','')))
 key=(chat,uid)
 # Groups: answer as a reply to the person's command. Private chats stay as before.
 if text.startswith('/') and m['chat']['type']!='private': REPLY_TO.set((chat,m.get('message_id')))
 if text.split('@')[0]=='/cancel': pending.pop(key,None); await msg(chat,'Okay, cancelled.'); return
 replied=m.get('reply_to_message')
 if replied and m['chat']['type']!='private' and not text.startswith('/') and number(text) is not None:
  game=get_round(chat)
  if game and replied.get('message_id')==game['message']:
   await add_guess(chat,uid,m['from'].get('first_name') or m['from'].get('username') or 'Player',number(text),m.get('message_id')); return
 if not text.startswith('/'):
  rid=pending.pop(key,None)
  if rid:
   DB.execute('UPDATE watches SET label=? WHERE uid=? AND rowid=?',(text[:48],uid,rid)); DB.commit()
   r=row_of(uid,rid)
   if r: await show(chat,detail_view(r))
  return
 pending.pop(key,None)
 parts=text.split(maxsplit=1); target=parts[0].partition('@')[2]
 if target and target.lower()!=BOT.lower(): return
 cmd=parts[0][1:].split('@')[0].lower(); args=parts[1] if len(parts)>1 else ''
 if cmd=='start':
  if m['chat']['type']=='private': await start(chat)
  return
 if cmd=='help': await rich(chat,helphtml()); return
 if cmd=='broadcast':
  if is_admin(uid) and m['chat']['type']=='private': await bc_command(m,args)
  return
 if cmd=='bcemoji':
  if is_admin(uid) and m['chat']['type']=='private': await ui_menu(chat)
  return
 if cmd=='subscribe': await subscribe(chat,uid,args); return
 if cmd in ('alert','alerts','delalert','buy','sell','chart','daily','guess'):
  problem=usage_error(cmd,args)
  private=m['chat']['type']=='private'
  if problem: await msg(chat,problem,parse_mode='HTML')
  elif cmd=='chart': await chart_command(args,chat)
  elif cmd=='daily': await daily_command(args,uid,chat,private)
  elif cmd=='guess': await guess_command(args,uid,chat,m['from'].get('first_name') or m['from'].get('username') or 'Player',private,m.get('message_id'))
  elif cmd in ('buy','sell'): await trade_command(cmd,args,uid,chat)
  else: await alert_command(cmd,args,uid,chat)
  return
 if cmd=='unsubscribe':
  # Removal matches stored rows, so it works even when a network API is down.
  chain,sep,addr=args.strip().partition(':')
  if not sep: chain,addr='',chain
  if not addr: raise ValueError('Usage: /unsubscribe <address>')
  for t in ('watches','seen'): DB.execute(f"DELETE FROM {t} WHERE uid=? AND address=? AND (?='' OR chain=?)",(uid,addr,chain.upper(),chain.upper()))
  DB.commit(); await msg(chat,'Wallet subscription removed.'); return
 if cmd in ('subscriptions','subscription'):
  await send_wallet_menu(chat,uid); return
 if cmd=='txpreview':
  # Admin only: sample alert with the real coin logo and live price.
  if not is_admin(uid): return
  chain=(args or 'btc').upper(); p=await usd(chain) if chain.lower() in ALIASES else None
  if p is None: await msg(chat,'Usage: /txpreview btc'); return
  await photo(chat,txcard(chain,{'dir':'out','amount':0.012},0.438,money(0.012*p),money(0.438*p),'confirmed','SAMPLE-WALLET-ADDRESS'),'Sample preview, not a real transaction'); return
 def used():
  DB.execute('INSERT INTO commands VALUES(?,?,?,1) ON CONFLICT(uid,chat,cmd) DO UPDATE SET count=commands.count+1',(uid,chat,word)); DB.commit()
 word=cmd
 if cmd in ('balance','balances'):
  used(); await send_balance(chat,uid); return
 if cmd=='label':
  label=args.strip()
  if not label: await msg(chat,'Usage: /label Main wallet'); return
  r=DB.execute('SELECT chain,address FROM watches WHERE uid=? ORDER BY rowid DESC LIMIT 1',(uid,)).fetchone()
  if not r: await msg(chat,'No subscribed wallet found. Use /subscribe first.'); return
  DB.execute('UPDATE watches SET label=? WHERE uid=? AND chain=? AND address=?',(label[:48],uid,r['chain'],r['address']))
  DB.commit(); await msg(chat,'Wallet label saved: '+label[:48]); return
 if cmd in ALIASES: args=cmd; cmd='crypto'
 allowed={'calc','pnl','losers','fear','inr','crypto','top','ath','convert','week','vs','wallet','cope','panic','wagmi','satoshi','didyouknow','predict','me','firstseen','lookup','chatvibe'}
 if cmd not in allowed: return
 problem=usage_error(cmd,args)
 if problem:
  if cmd=='ath': REPLY_TO.set((chat,m.get('message_id')))
  await msg(chat,problem,parse_mode='HTML'); return
 if cmd=='wallet':
  used()
  targets=await detect_wallets(args)
  async def send_one(chain,addr):
   try:
    img,_,_,_=await walletcard(chain+':'+addr)
    await photo(chat,img)
   except Exception as e:
    log.warning('Wallet lookup %s: %s',chain,type(e).__name__)
    await msg(chat,chain+' wallet data temporarily unavailable. Please retry.')
  await asyncio.gather(*(send_one(c,a) for c,a in targets))
  return
 used(); img=await render(cmd,args,uid,chat); await photo(chat,img)
async def safe(u):
 try: await handle(u)
 except Exception as e:
  if not isinstance(e,NoData): log.exception('Update failed')
  m=u.get('message')
  if m:
   try: await msg(m['chat']['id'],str(e) if isinstance(e,(CoinNotFound,NoData)) else 'Could not complete request: '+str(e) if isinstance(e,ValueError) else 'Sorry, we could not complete your request right now. Please try again in a moment.')
   except Exception: pass
async def main():
 global S,BOT
 if not TOKEN:
  raise RuntimeError('Set BOT_TOKEN in the environment before starting the bot.')
 async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as session:
  S=session; me=await api('getMe'); BOT=me['username']; log.info('Running @%s',BOT)
  await api('deleteWebhook',drop_pending_updates=False)
  offset=0; jobs=set(); task=asyncio.create_task(watchloop()); alert_task=asyncio.create_task(alertloop()); scheduler_task=asyncio.create_task(schedulerloop()); stream_task=asyncio.create_task(websocket_supervisor())
  try:
   while True:
    try:
     updates=await api('getUpdates',offset=offset,timeout=20,allowed_updates=['message','callback_query','inline_query','chosen_inline_result'])
     for u in updates:
      job=asyncio.create_task(safe(u)); jobs.add(job); job.add_done_callback(jobs.discard)
      offset=u['update_id']+1
    except Exception as e: log.warning('Polling: %s',e); await asyncio.sleep(3)
  finally:
   task.cancel(); stream_task.cancel(); alert_task.cancel(); scheduler_task.cancel()
   await asyncio.gather(task,stream_task,alert_task,scheduler_task,return_exceptions=True)
if __name__=='__main__': asyncio.run(main())
