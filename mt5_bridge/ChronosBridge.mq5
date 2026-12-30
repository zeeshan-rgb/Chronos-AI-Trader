//+------------------------------------------------------------------+
//| ChronosBridge.mq5 - carries out Chronos's MT5 orders               |
//|                                                                  |
//| SETUP (use a DEMO account)                                        |
//| 1. In Chronos's .env set MT5_ENABLED=true and restart Chronos.     |
//| 2. MT5: Tools > Options > Expert Advisors > tick "Allow WebRequest |
//|    for listed URL" and add  http://127.0.0.1:8000                 |
//| 3. Compile this file in MetaEditor and attach it to one chart.    |
//| 4. Paste the token from data_store\bridge_token.txt into the      |
//|    BridgeToken input.                                             |
//|                                                                  |
//| It never needs your MT5 password. It refuses to trade on a real   |
//| account unless EnableLive is true here AND live trading is        |
//| switched on in Chronos. Automatic trades (demo_only) are refused  |
//| on a real account whatever the switches say.                      |
//|                                                                  |
//| Every order carries Chronos's order id. An id that was already    |
//| tried is never sent again, also after a restart of MT5.           |
//+------------------------------------------------------------------+
#property strict
#property version "2.20"

input string ChronosURL  = "http://127.0.0.1:8000";
input string BridgeToken = "";
input int    PollSeconds = 3;
input double LotCap      = 0.10;   // largest currency order in lots
input double ValueCap    = 5000;   // largest order in shares, metals, coins..., in account money
input bool   EnableLive  = false;  // real accounts stay blocked while false

#define MAGIC 20260815
#define BRIDGE 220                  // told to Chronos: what this bridge can do
#define TRIED "CHR_"               // global variable prefix: ids already tried

string MapSymbol(string s)
  {
   if(s=="BTCUSDT") return "BTCUSD";
   if(s=="ETHUSDT") return "ETHUSD";
   // add your broker's names here if they differ, e.g. "EURUSD.a"
   return s;
  }

string UnmapSymbol(string s)
  {
   if(s=="BTCUSD") return "BTCUSDT";
   if(s=="ETHUSD") return "ETHUSDT";
   return s;
  }

bool IsDemo() { return AccountInfoInteger(ACCOUNT_TRADE_MODE)==ACCOUNT_TRADE_MODE_DEMO; }
bool MayTrade() { return IsDemo() || EnableLive; }

int OnInit()
  {
   if(StringLen(BridgeToken)<20)
     { Print("Chronos: set the BridgeToken input first"); return(INIT_PARAMETERS_INCORRECT); }
   if(!IsDemo() && !EnableLive)
      Print("Chronos: this is NOT a demo account; orders will be refused");
   EventSetTimer(PollSeconds);
   return(INIT_SUCCEEDED);
  }

// which of Chronos's markets this broker offers, with the smallest steps in units
datetime marketsSent = 0;
void Markets()
  {
   string body, reply;
   if(!Http("GET","/mt5/watch","",body)) return;
   string all[];
   int n = StringSplit(Field(body,"symbols"),',',all);
   string rows = "";
   for(int i=0; i<n; i++)
     {
      string name = MapSymbol(all[i]);
      bool custom = false;
      if(!SymbolExist(name,custom) || custom) continue;
      if(SymbolInfoInteger(name,SYMBOL_TRADE_MODE)!=SYMBOL_TRADE_MODE_FULL) continue;
      double contract = SymbolInfoDouble(name,SYMBOL_TRADE_CONTRACT_SIZE);
      double step = SymbolInfoDouble(name,SYMBOL_VOLUME_STEP);
      double least = SymbolInfoDouble(name,SYMBOL_VOLUME_MIN);
      if(contract<=0 || step<=0 || least<=0) continue;
      rows += (rows==""?"":",")+"{\"symbol\":\""+all[i]+"\",\"step\":"+Num(step*contract)+
              ",\"min\":"+Num(least*contract)+"}";
     }
   if(Http("POST","/mt5/markets","{\"markets\":["+rows+"]}",reply)) marketsSent = TimeLocal();
  }

void OnDeinit(const int reason) { EventKillTimer(); }

//--- HTTP -----------------------------------------------------------
bool Http(string method, string path, string body, string &reply)
  {
   char data[], result[]; string headers_out;
   string headers = "Content-Type: application/json\r\nX-Bridge-Token: "+BridgeToken+"\r\n";
   if(body!="")
     {
      int n = StringToCharArray(body, data, 0, WHOLE_ARRAY, CP_UTF8);
      ArrayResize(data, n-1);                       // drop the closing zero
     }
   ResetLastError();
   int code = WebRequest(method, ChronosURL+path, headers, 5000, data, result, headers_out);
   if(code==-1) { Print("Chronos: WebRequest failed, error ", GetLastError(),
                        " (is the URL allowed in Options?)"); return false; }
   reply = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
   if(code!=200) { Print("Chronos: ", path, " answered ", code, " ", reply); return false; }
   return true;
  }

//--- a value inside ONE flat JSON object ----------------------------
string Field(string obj, string key)
  {
   int p = StringFind(obj, "\""+key+"\"");
   if(p<0) return "";
   p = StringFind(obj, ":", p);
   if(p<0) return "";
   p++;
   while(StringGetCharacter(obj,p)==' ') p++;
   bool quoted = (StringGetCharacter(obj,p)=='"');
   if(quoted) p++;
   int e = p;
   while(e<StringLen(obj))
     {
      ushort c = StringGetCharacter(obj,e);
      if(quoted ? c=='"' : (c==',' || c=='}')) break;
      e++;
     }
   return StringSubstr(obj, p, e-p);
  }

string Num(double v, int digits=8) { return DoubleToString(v, digits); }

//--- the order id travels in the position comment -------------------
string ShortId(string id) { return StringSubstr(id, 4, 16); }     // "ord_" + 16 hex
string FullId(string comment)
  { return StringSubstr(comment,0,4)=="CHR:" ? "ord_"+StringSubstr(comment,4,16) : ""; }

bool Tried(string id) { return GlobalVariableCheck(TRIED+ShortId(id)); }
bool MarkTried(string id)
  {
   if(GlobalVariableSet(TRIED+ShortId(id), (double)TimeLocal())==0) return false;
   GlobalVariablesFlush();                          // on disk before the order goes out
   return true;
  }

void Ack(string id, bool ok, string ticket, double price, double qty, string error)
  {
   string reply;
   StringReplace(error, "\"", "'");
   Http("POST", "/mt5/ack", "{\"id\":\""+id+"\",\"ok\":"+(ok?"true":"false")+
        ",\"ticket\":\""+ticket+"\",\"price\":"+Num(price)+",\"qty\":"+Num(qty)+
        ",\"error\":\""+error+"\"}", reply);
  }

ENUM_ORDER_TYPE_FILLING Filling(string symbol)
  {
   long m = SymbolInfoInteger(symbol, SYMBOL_FILLING_MODE);
   if((m & SYMBOL_FILLING_FOK)!=0) return ORDER_FILLING_FOK;
   if((m & SYMBOL_FILLING_IOC)!=0) return ORDER_FILLING_IOC;
   return ORDER_FILLING_RETURN;
  }

//--- open one approved order ----------------------------------------
void Open(string o)
  {
   string id = Field(o,"id"), side = Field(o,"side");
   string symbol = MapSymbol(Field(o,"symbol"));
   double qty = StringToDouble(Field(o,"qty"));
   double sl = StringToDouble(Field(o,"sl")), tp = StringToDouble(Field(o,"tp"));
   double low = StringToDouble(Field(o,"price_low")), high = StringToDouble(Field(o,"price_high"));

   if(StringLen(id)!=20) { Print("Chronos: bad order id"); return; }
   if(Tried(id)) { Print("Chronos: ", id, " was already tried; not sent again"); return; }
   if(!MayTrade()) { Ack(id,false,"",0,0,"not a demo account and EnableLive is false"); return; }
   if(Field(o,"demo_only")=="yes" && !IsDemo())
     { Ack(id,false,"",0,0,"automatic trades are for a demo account only"); return; }
   if(side!="BUY" && side!="SELL") { Ack(id,false,"",0,0,"bad side"); return; }
   if(!SymbolSelect(symbol,true)) { Ack(id,false,"",0,0,"symbol not at this broker: "+symbol); return; }

   // a symbol just added to Market Watch has no price for a moment: wait up
   // to 5 s for its first tick instead of failing the order
   MqlTick t;
   bool fresh=false;
   for(int i=0; i<20 && !fresh; i++)
     {
      fresh = SymbolInfoTick(symbol,t) && t.time>0 && TimeTradeServer()-t.time<=60;
      if(!fresh) Sleep(250);
     }
   if(!fresh) { Ack(id,false,"",0,0,"no fresh price for "+symbol+" (last tick "+
                    TimeToString(t.time,TIME_DATE|TIME_SECONDS)+", server "+
                    TimeToString(TimeTradeServer(),TIME_DATE|TIME_SECONDS)+")"); return; }
   double price = side=="BUY" ? t.ask : t.bid;
   if(price<low || price>high) { Ack(id,false,"",0,0,"price left the approved band"); return; }
   if(side=="BUY" ? !(sl<price && tp>price) : !(sl>price && tp<price))
     { Ack(id,false,"",0,0,"stop or target on the wrong side"); return; }

   // units -> lots, always rounded DOWN
   double contract = SymbolInfoDouble(symbol,SYMBOL_TRADE_CONTRACT_SIZE);
   double step = SymbolInfoDouble(symbol,SYMBOL_VOLUME_STEP);
   double minv = SymbolInfoDouble(symbol,SYMBOL_VOLUME_MIN);
   if(contract<=0 || step<=0) { Ack(id,false,"",0,0,"no contract details"); return; }
   double cap = LotCap;
   if(contract<1000)                                  // not a currency: a lot says little, use its value
     {
      double tick = SymbolInfoDouble(symbol,SYMBOL_TRADE_TICK_SIZE);
      double worth = tick>0 ? price/tick*SymbolInfoDouble(symbol,SYMBOL_TRADE_TICK_VALUE) : 0;
      if(worth<=0) { Ack(id,false,"",0,0,"the value of one lot is not known"); return; }
      cap = ValueCap/worth;
     }
   double lots = MathFloor(MathMin(qty/contract, cap)/step+1e-9)*step;
   if(lots<minv) { Ack(id,false,"",0,0,"size is below the broker's smallest lot"); return; }

   int digits = (int)SymbolInfoInteger(symbol,SYMBOL_DIGITS);
   MqlTradeRequest req; MqlTradeResult res; MqlTradeCheckResult chk;
   ZeroMemory(req); ZeroMemory(res); ZeroMemory(chk);
   req.action = TRADE_ACTION_DEAL;  req.symbol = symbol;  req.volume = NormalizeDouble(lots,8);
   req.type = side=="BUY" ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   req.price = price;  req.sl = NormalizeDouble(sl,digits);  req.tp = NormalizeDouble(tp,digits);
   req.deviation = 20;  req.magic = MAGIC;  req.comment = "CHR:"+ShortId(id);
   req.type_filling = Filling(symbol);
   if(!OrderCheck(req,chk)) { Ack(id,false,"",0,0,"broker check: "+chk.comment); return; }
   if(!MarkTried(id)) { Ack(id,false,"",0,0,"could not record the order id"); return; }

   bool sent = OrderSend(req,res);
   if(sent && (res.retcode==TRADE_RETCODE_DONE || res.retcode==TRADE_RETCODE_DONE_PARTIAL))
      Ack(id,true,IntegerToString((long)res.order),res.price,res.volume*contract,"");
   else if(res.retcode==TRADE_RETCODE_TIMEOUT || res.retcode==TRADE_RETCODE_CONNECTION)
      Print("Chronos: no clear answer for ", id, "; the next report will settle it");
   else
      Ack(id,false,"",0,0,"rejected, code "+IntegerToString((int)res.retcode));
  }

//--- the position of one order: by its comment, or by its number when
//    the broker changed the comment. Selects it. ----------------------
ulong Find(string id, string number)
  {
   for(int i=PositionsTotal()-1; i>=0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket==0 || PositionGetInteger(POSITION_MAGIC)!=MAGIC) continue;
      if(FullId(PositionGetString(POSITION_COMMENT))==id ||
         (number!="" && IntegerToString(PositionGetInteger(POSITION_IDENTIFIER))==number)) return ticket;
     }
   return 0;
  }

//--- close a part, down to the units that should stay -----------------
void Reduce(string o)
  {
   ulong ticket = Find(Field(o,"id"),Field(o,"ticket"));
   if(ticket==0) return;
   string symbol = PositionGetString(POSITION_SYMBOL);
   double contract = SymbolInfoDouble(symbol,SYMBOL_TRADE_CONTRACT_SIZE);
   double step = SymbolInfoDouble(symbol,SYMBOL_VOLUME_STEP);
   double have = PositionGetDouble(POSITION_VOLUME), units = StringToDouble(Field(o,"qty"));
   if(contract<=0 || step<=0 || units<=0) return;
   double part = MathRound((have-units/contract)/step)*step;
   if(part<step/2) return;                            // already done
   if(part<SymbolInfoDouble(symbol,SYMBOL_VOLUME_MIN)-1e-9 ||
      have-part<SymbolInfoDouble(symbol,SYMBOL_VOLUME_MIN)-1e-9) return;
   bool buy = PositionGetInteger(POSITION_TYPE)==POSITION_TYPE_BUY;
   MqlTradeRequest req; MqlTradeResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL;  req.position = ticket;  req.symbol = symbol;
   req.volume = NormalizeDouble(part,8);
   req.type = buy ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
   req.price = SymbolInfoDouble(symbol, buy ? SYMBOL_BID : SYMBOL_ASK);
   req.deviation = 50;  req.magic = MAGIC;  req.type_filling = Filling(symbol);
   if(!OrderSend(req,res)) Print("Chronos: partial close failed, code ", res.retcode);
  }

//--- move the stop closer, never further away -------------------------
void MoveStop(string o)
  {
   ulong ticket = Find(Field(o,"id"),Field(o,"ticket"));
   if(ticket==0) return;
   string symbol = PositionGetString(POSITION_SYMBOL);
   bool buy = PositionGetInteger(POSITION_TYPE)==POSITION_TYPE_BUY;
   double sl = NormalizeDouble(StringToDouble(Field(o,"sl")),(int)SymbolInfoInteger(symbol,SYMBOL_DIGITS));
   double now = PositionGetDouble(POSITION_SL);
   if(sl<=0 || (now>0 && (buy ? sl<=now : sl>=now))) return;
   MqlTradeRequest req; MqlTradeResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_SLTP;  req.position = ticket;  req.symbol = symbol;
   req.sl = sl;  req.tp = PositionGetDouble(POSITION_TP);  req.magic = MAGIC;
   if(!OrderSend(req,res)) Print("Chronos: moving the stop failed, code ", res.retcode);
  }

//--- close the position of one order --------------------------------
void Close(string o)
  {
   string id = Field(o,"id"), number = Field(o,"ticket");
   for(int i=PositionsTotal()-1; i>=0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket==0 || PositionGetInteger(POSITION_MAGIC)!=MAGIC) continue;
      if(FullId(PositionGetString(POSITION_COMMENT))!=id &&
         (number=="" || IntegerToString(PositionGetInteger(POSITION_IDENTIFIER))!=number)) continue;
      string symbol = PositionGetString(POSITION_SYMBOL);
      bool buy = PositionGetInteger(POSITION_TYPE)==POSITION_TYPE_BUY;
      MqlTradeRequest req; MqlTradeResult res;
      ZeroMemory(req); ZeroMemory(res);
      req.action = TRADE_ACTION_DEAL;  req.position = ticket;  req.symbol = symbol;
      req.volume = PositionGetDouble(POSITION_VOLUME);
      req.type = buy ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
      req.price = SymbolInfoDouble(symbol, buy ? SYMBOL_BID : SYMBOL_ASK);
      req.deviation = 50;  req.magic = MAGIC;  req.type_filling = Filling(symbol);
      if(!OrderSend(req,res)) Print("Chronos: close failed, code ", res.retcode);
     }
  }

//--- report account, positions and finished orders -------------------
double ClosedSince(datetime from)
  {
   double sum = 0;
   if(!HistorySelect(from, TimeCurrent()+60)) return 0;
   for(int i=0; i<HistoryDealsTotal(); i++)
     {
      ulong d = HistoryDealGetTicket(i);
      if(HistoryDealGetInteger(d,DEAL_MAGIC)!=MAGIC && HistoryDealGetInteger(d,DEAL_ENTRY)!=DEAL_ENTRY_OUT)
         continue;
      double pnl = HistoryDealGetDouble(d,DEAL_PROFIT)+HistoryDealGetDouble(d,DEAL_SWAP)
                   +HistoryDealGetDouble(d,DEAL_COMMISSION);
      if(HistoryDealGetInteger(d,DEAL_TYPE)<=DEAL_TYPE_SELL) sum += pnl;
     }
   return sum;
  }

string Why(long reason)
  {
   if(reason==DEAL_REASON_SL) return "stop hit";
   if(reason==DEAL_REASON_TP) return "target hit";
   if(reason==DEAL_REASON_SO) return "closed by the broker: margin too low";
   if(reason==DEAL_REASON_EXPERT) return "closed from Chronos";
   return "closed by hand";
  }

// Chronos's finished trades of the last 60 days, newest first, at most 50: a trade
// may be open over weekends, and Chronos may have been off when it closed.
string Finished()
  {
   string out = "";  int found = 0;
   if(!HistorySelect(TimeCurrent()-60*86400, TimeCurrent()+60)) return "";
   int n = HistoryDealsTotal();
   // broker time -> world time, to the quarter of an hour
   long shift = (long)MathRound((double)(TimeTradeServer()-TimeGMT())/900.0)*900;
   for(int i=0; i<n && found<50; i++)
     {
      ulong first = HistoryDealGetTicket(n-1-i);      // from the newest opening deal back
      if(HistoryDealGetInteger(first,DEAL_ENTRY)!=DEAL_ENTRY_IN) continue;
      if(HistoryDealGetInteger(first,DEAL_MAGIC)!=MAGIC) continue;
      long pos = HistoryDealGetInteger(first,DEAL_POSITION_ID);
      double pnl = 0, volume = 0, price = 0;  long closed = 0, reason = 0;
      for(int k=0; k<n; k++)
        {
         ulong d = HistoryDealGetTicket(k);
         if(HistoryDealGetInteger(d,DEAL_POSITION_ID)!=pos) continue;
         pnl += HistoryDealGetDouble(d,DEAL_PROFIT)+HistoryDealGetDouble(d,DEAL_SWAP)
                +HistoryDealGetDouble(d,DEAL_COMMISSION)+HistoryDealGetDouble(d,DEAL_FEE);
         if(HistoryDealGetInteger(d,DEAL_ENTRY)==DEAL_ENTRY_IN)
           { volume += HistoryDealGetDouble(d,DEAL_VOLUME); continue; }
         volume -= HistoryDealGetDouble(d,DEAL_VOLUME);
         price = HistoryDealGetDouble(d,DEAL_PRICE);
         closed = HistoryDealGetInteger(d,DEAL_TIME);
         reason = HistoryDealGetInteger(d,DEAL_REASON);
        }
      if(closed==0 || volume>0.0000001) continue;     // still open, or partly
      out += (out==""?"":",")+"{\"id\":\""+FullId(HistoryDealGetString(first,DEAL_COMMENT))+
             "\",\"ticket\":\""+IntegerToString(pos)+"\",\"pnl\":"+Num(pnl,2)+
             ",\"price\":"+Num(price)+",\"time\":"+IntegerToString(closed-shift)+
             ",\"reason\":\""+Why(reason)+"\"}";
      found++;
     }
   return out;
  }

void Sync()
  {
   string pos = "";
   for(int i=0; i<PositionsTotal(); i++)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket==0) continue;
      string symbol = PositionGetString(POSITION_SYMBOL);
      string id = FullId(PositionGetString(POSITION_COMMENT));
      // the position number equals the ticket of the order that opened it,
      // so Chronos still knows the position if the broker changes the comment
      string number = IntegerToString(PositionGetInteger(POSITION_IDENTIFIER));
      if(id=="") id = "manual-"+number;
      double units = PositionGetDouble(POSITION_VOLUME)*SymbolInfoDouble(symbol,SYMBOL_TRADE_CONTRACT_SIZE);
      pos += (pos==""?"":",")+"{\"id\":\""+id+"\",\"ticket\":\""+number+"\",\"symbol\":\""+UnmapSymbol(symbol)+
             "\",\"side\":\""+(PositionGetInteger(POSITION_TYPE)==POSITION_TYPE_BUY?"BUY":"SELL")+
             "\",\"qty\":"+Num(units)+",\"entry\":"+Num(PositionGetDouble(POSITION_PRICE_OPEN))+
             ",\"sl\":"+Num(PositionGetDouble(POSITION_SL))+",\"tp\":"+Num(PositionGetDouble(POSITION_TP))+
             ",\"price\":"+Num(PositionGetDouble(POSITION_PRICE_CURRENT))+
             ",\"pnl\":"+Num(PositionGetDouble(POSITION_PROFIT),2)+"}";
     }
   datetime day = StringToTime(TimeToString(TimeCurrent(),TIME_DATE));
   MqlDateTime dt; TimeToStruct(day,dt);
   datetime week = day - ((dt.day_of_week+6)%7)*86400;
   double weekPnl = ClosedSince(week);
   double dayPnl  = ClosedSince(day);
   string closed  = Finished();
   string reply;
   Http("POST","/mt5/sync","{\"demo\":"+(IsDemo()?"true":"false")+
        ",\"bridge\":"+IntegerToString(BRIDGE)+
        ",\"currency\":\""+AccountInfoString(ACCOUNT_CURRENCY)+"\""+
        ",\"balance\":"+Num(AccountInfoDouble(ACCOUNT_BALANCE),2)+
        ",\"equity\":"+Num(AccountInfoDouble(ACCOUNT_EQUITY),2)+
        ",\"day_pnl\":"+Num(dayPnl,2)+",\"week_pnl\":"+Num(weekPnl,2)+
        ",\"positions\":["+pos+"],\"closed\":["+closed+"]}", reply);
  }

//--- main loop -------------------------------------------------------
void OnTimer()
  {
   if(TimeLocal()-marketsSent>3600) Markets();
   Sync();
   string body;
   if(!Http("GET","/mt5/commands","",body)) return;
   int p = StringFind(body,"[");                     // commands hold no nested objects
   while(p>=0)
     {
      int a = StringFind(body,"{",p);
      if(a<0) break;
      int b = StringFind(body,"}",a);
      if(b<0) break;
      string o = StringSubstr(body,a,b-a+1);         // exactly one order
      string action = Field(o,"action");
      if(action=="OPEN") Open(o);
      else if(action=="CLOSE") Close(o);
      else if(action=="REDUCE") Reduce(o);
      else if(action=="STOP") MoveStop(o);
      p = b+1;
     }
  }
//+------------------------------------------------------------------+
