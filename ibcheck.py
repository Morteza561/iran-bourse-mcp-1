import asyncio,json
from iran_bourse_mcp.service import Bourse
async def main():
 b=Bourse()
 for name,fn in [('filings',lambda:b.codal_filings('فولاد',limit=3)),('letter',lambda:b.codal_letter(1645701)),('monthly',lambda:b.monthly_activity('فولاد',months=1))]:
  try:
   x=await fn(); print(name,'OK',len(json.dumps(x,ensure_ascii=False)),str(x)[:180])
  except Exception as e: print(name,'FAIL',type(e).__name__,e)
 await b.aclose()
asyncio.run(main())
