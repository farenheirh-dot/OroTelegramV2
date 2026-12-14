#property strict
#property version   "1.0"
#property description "Closes OroTelegram SELL positions when Bid reaches their signal TP."

input ulong InpOroTelegramMagic = 71212417;
input bool  InpDemoOnly = true;
input uint  InpDeviationPoints = 30;
input uint  InpCheckIntervalMs = 50;

int OnInit()
  {
   if(InpDemoOnly && AccountInfoInteger(ACCOUNT_TRADE_MODE)!=ACCOUNT_TRADE_MODE_DEMO)
     {
      Print("OroTelegram Sell Bid TP: blocked; this EA is configured for DEMO accounts only.");
      return(INIT_FAILED);
     }

   uint interval=InpCheckIntervalMs;
   if(interval<10)
      interval=10;
   EventSetMillisecondTimer((int)interval);
   Print("OroTelegram Sell Bid TP active. BUY positions are not modified; server SL/TP remain in place.");
   CheckPositions();
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
  }

void OnTick()
  {
   CheckPositions();
  }

void OnTimer()
  {
   CheckPositions();
  }

void CheckPositions()
  {
   if(!TerminalInfoInteger(TERMINAL_CONNECTED) ||
      !TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) ||
      !MQLInfoInteger(MQL_TRADE_ALLOWED))
      return;

   for(int index=PositionsTotal()-1; index>=0; --index)
     {
      ulong ticket=PositionGetTicket(index);
      if(ticket==0)
         continue;

      if((ulong)PositionGetInteger(POSITION_MAGIC)!=InpOroTelegramMagic)
         continue;
      if((ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE)!=POSITION_TYPE_SELL)
         continue;

      double target=PositionGetDouble(POSITION_TP);
      if(target<=0.0)
         continue;

      string symbol=PositionGetString(POSITION_SYMBOL);
      MqlTick tick;
      if(!SymbolInfoTick(symbol,tick))
         continue;

      // MT5's regular SELL TP is triggered by Ask. OroTelegram signals are
      // read from Bid-based charts, so this custom rule closes when Bid itself
      // reaches the TP. Keep the original TP set at MT5 as a broker-side fallback.
      if(tick.bid<=target)
         CloseSellAtBidTarget(ticket,symbol,tick.ask,target,tick.bid);
     }
  }

void CloseSellAtBidTarget(const ulong ticket,
                          const string symbol,
                          const double ask,
                          const double target,
                          const double bid)
  {
   if(!PositionSelectByTicket(ticket))
      return;

   double volume=PositionGetDouble(POSITION_VOLUME);
   if(volume<=0.0)
      return;

   MqlTradeRequest request={};
   MqlTradeResult result={};
   request.action=TRADE_ACTION_DEAL;
   request.position=ticket;
   request.symbol=symbol;
   request.volume=volume;
   request.type=ORDER_TYPE_BUY;
   request.price=ask;
   request.deviation=InpDeviationPoints;
   request.magic=InpOroTelegramMagic;
   request.comment="OTG_BID_TP";
   request.type_time=ORDER_TIME_GTC;
   request.type_filling=GetFillingMode(symbol);

   ResetLastError();
   bool sent=OrderSend(request,result);
   int digits=(int)SymbolInfoInteger(symbol,SYMBOL_DIGITS);
   if(sent && (result.retcode==TRADE_RETCODE_DONE ||
               result.retcode==TRADE_RETCODE_DONE_PARTIAL))
     {
      Print("OroTelegram SELL TP closed by Bid: ticket=",ticket,
            " symbol=",symbol," Bid=",DoubleToString(bid,digits),
            " TP=",DoubleToString(target,digits)," retcode=",result.retcode);
      return;
     }

   Print("OroTelegram SELL TP close failed: ticket=",ticket,
         " symbol=",symbol," Bid=",DoubleToString(bid,digits),
         " TP=",DoubleToString(target,digits)," retcode=",result.retcode,
         " error=",GetLastError()," comment=",result.comment);
  }

ENUM_ORDER_TYPE_FILLING GetFillingMode(const string symbol)
  {
   long mode=SymbolInfoInteger(symbol,SYMBOL_FILLING_MODE);
   if((mode & SYMBOL_FILLING_IOC)==SYMBOL_FILLING_IOC)
      return(ORDER_FILLING_IOC);
   if((mode & SYMBOL_FILLING_FOK)==SYMBOL_FILLING_FOK)
      return(ORDER_FILLING_FOK);
   return(ORDER_FILLING_RETURN);
  }

