from read_book import *
for i,sh in [(23,2),(24,3),(27,1),(28,2),(49,0),(51,0),(30,1)]:
 print(i,books[i]['name'])
 found=set()
 for n,row in rows(i,sh,130):
  for k,(val,f) in row.items():
   if not f: continue
   for w in ('DIV_SYS','SA_SYS','CV_SYS','累计红利保额','费率表','周年红利','基本保额!','现金价值!','法准!','现价数据!'):
    if w in f and w not in found:
     print(k+str(n),str(val)[:9],f[:170]);found.add(w)

