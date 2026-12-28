//+------------------------------------------------------------------+
//|  guardian.mq5 - the last guard, the one that survives the bot     |
//|                                                                   |
//|  Every position the Python bot opens now carries a stop the       |
//|  broker itself holds, so a dead bot no longer means an unbounded  |
//|  loss. One hole is left: PENDING ORDERS. A buy stop sitting in    |
//|  the book fires whether or not the bot is alive, and the position |
//|  it creates has nobody watching it.                               |
//|                                                                   |
//|  This expert watches a heartbeat file the bot rewrites every few  |
//|  seconds. When it goes stale, it cancels the bot's pending orders |
//|  so none can fire unattended. It runs inside the terminal, so it  |
//|  survives the Python process dying, the machine's network going,  |
//|  and the bot being killed.                                        |
//|                                                                   |
//|  It CANCELS rather than CLOSES by default, deliberately. Open     |
//|  positions have stops; closing them because a process hiccuped    |
//|  would realise real losses for no reason. Pending orders have no  |
//|  protection and cost nothing to cancel. Closing is opt-in.        |
//|                                                                   |
//|  Magic 0 is the owner's own hand. It is never touched, dead bot   |
//|  or not.                                                          |
//|                                                                   |
//|  The decision below is a transcription of verdict() in            |
//|  guardian.py, which is unit-tested. Change one, change the other. |
//+------------------------------------------------------------------+
#property copyright "range-harvester"
#property version   "1.00"
#property strict

#include <Trade\Trade.mqh>

input string   HeartbeatFile   = "rh_heartbeat.txt"; // in MQL5\Files
input int      StaleSeconds    = 180;    // silence before the bot counts as dead
input int      CheckSeconds    = 5;      // how often to look
input bool     ClosePositions  = false;  // opt-in: they already carry stops
input bool     CancelPendings  = true;   // the hole this exists to close
input string   Magics          = "777111,777222,777333,777444,777555,777666,777777";
input bool     AlertOnTrip     = true;

CTrade   trade;
bool     g_seen    = false;   // a valid heartbeat has been read at least once
bool     g_tripped = false;   // acted already; latch until the bot returns
long     g_magics[];

//+------------------------------------------------------------------+
int OnInit()
{
   ParseMagics(Magics);
   if(ArraySize(g_magics) == 0)
   {
      Print("guardian: no magic numbers configured - refusing to run blind");
      return(INIT_PARAMETERS_INCORRECT);
   }
   if(StaleSeconds < 30)
   {
      Print("guardian: StaleSeconds below 30 would trip on an ordinary pause");
      return(INIT_PARAMETERS_INCORRECT);
   }
   EventSetTimer(MathMax(1, CheckSeconds));
   PrintFormat("guardian: watching %s, stale after %ds, cancel=%s close=%s",
               HeartbeatFile, StaleSeconds,
               CancelPendings ? "yes" : "no", ClosePositions ? "yes" : "no");
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason) { EventKillTimer(); }

//+------------------------------------------------------------------+
//| Magic 0 is the owner's own hand and is never ours, even if it     |
//| somehow appears in the list.                                      |
//+------------------------------------------------------------------+
void ParseMagics(string csv)
{
   ArrayResize(g_magics, 0);
   string parts[];
   int n = StringSplit(csv, ',', parts);
   for(int i = 0; i < n; i++)
   {
      string s = parts[i];
      StringTrimLeft(s); StringTrimRight(s);
      if(StringLen(s) == 0) continue;
      long m = (long)StringToInteger(s);
      if(m == 0) continue;                       // never adopt manual trades
      int k = ArraySize(g_magics);
      ArrayResize(g_magics, k + 1);
      g_magics[k] = m;
   }
}

bool IsOurs(long magic)
{
   if(magic == 0) return(false);                 // the owner's, always
   for(int i = 0; i < ArraySize(g_magics); i++)
      if(g_magics[i] == magic) return(true);
   return(false);
}

//+------------------------------------------------------------------+
//| Read the heartbeat. Returns 0 when missing or corrupt - the       |
//| caller treats 0 as "no reading", never as "the epoch", which      |
//| would look like the oldest heartbeat possible.                    |
//+------------------------------------------------------------------+
datetime ReadHeartbeat()
{
   int h = FileOpen(HeartbeatFile, FILE_READ | FILE_TXT | FILE_ANSI | FILE_SHARE_READ
                                   | FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE) return(0);
   string line = FileReadString(h);
   FileClose(h);
   StringTrimLeft(line); StringTrimRight(line);
   if(StringLen(line) == 0) return(0);
   long v = (long)StringToInteger(line);
   if(v <= 0) return(0);
   return((datetime)v);
}

//+------------------------------------------------------------------+
void OnTimer()
{
   datetime beat = ReadHeartbeat();
   datetime now  = TimeCurrent();

   if(beat > 0)
   {
      g_seen = true;
      long age = (long)now - (long)beat;

      if(age < 0)
      {
         // A heartbeat from the future means the clocks disagree, not that the bot
         // is healthy. Acting on a skew would be worse than ignoring it.
         if(-age > MathMax(StaleSeconds, 60))
            PrintFormat("guardian: heartbeat %d s in the future - check the clocks", -age);
         return;
      }
      if(age <= StaleSeconds)
      {
         if(g_tripped)
         {
            g_tripped = false;                   // the bot is back; re-arm
            Print("guardian: heartbeat returned, re-armed");
         }
         return;
      }
      if(!g_tripped) Trip(StringFormat("no heartbeat for %d s", (int)age));
      return;
   }

   // No reading at all. If the bot has never checked in, it simply has not started
   // yet - cancelling the book on a terminal opened before the bot would be wrong.
   if(!g_seen) return;
   if(!g_tripped) Trip("heartbeat file vanished or became unreadable");
}

//+------------------------------------------------------------------+
void Trip(string why)
{
   g_tripped = true;
   int cancelled = 0, closed = 0, failed = 0;

   if(CancelPendings)
   {
      for(int i = OrdersTotal() - 1; i >= 0; i--)
      {
         ulong ticket = OrderGetTicket(i);
         if(ticket == 0) continue;
         if(!IsOurs((long)OrderGetInteger(ORDER_MAGIC))) continue;
         if(trade.OrderDelete(ticket)) cancelled++;
         else { failed++;
                PrintFormat("guardian: could not cancel #%I64u (%d)", ticket,
                            trade.ResultRetcode()); }
      }
   }

   if(ClosePositions)
   {
      for(int i = PositionsTotal() - 1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);
         if(ticket == 0) continue;
         if(!IsOurs((long)PositionGetInteger(POSITION_MAGIC))) continue;
         if(trade.PositionClose(ticket)) closed++;
         else { failed++;
                PrintFormat("guardian: could not close #%I64u (%d)", ticket,
                            trade.ResultRetcode()); }
      }
   }

   string msg = StringFormat("GUARDIAN TRIPPED: %s. cancelled %d, closed %d, failed %d",
                             why, cancelled, closed, failed);
   Print(msg);
   if(AlertOnTrip) { Alert(msg); SendNotification(msg); }
}
//+------------------------------------------------------------------+
