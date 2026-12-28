"""30-question test for Company Brain (default extractive mode, no API key).
Run from the repo root:  python3 evals/company_brain_eval.py
Pass rule, answerable: the main answer text contains every expected fact AND the top source is the right document.
Pass rule, not in documents: the app says it has no confident answer."""
import csv, os, sys
sys.path.insert(0, os.getcwd()); os.environ.pop("ANTHROPIC_API_KEY", None)
from brain.qa import ask
A=[ # question, expected facts, source file
("Who won the 2014 World Cup?",["Germany"],"04-"),
("What was the final score in 2006?",["1–1"],"06-"),
("Who won the Golden Ball in 2010?",["Diego Forlán"],"05-"),
("How many teams played in the 1994 World Cup?",["24"],"09-"),
("Who was top scorer at the 1998 World Cup?",["Šuker"],"08-"),
("Which countries hosted the 2002 World Cup?",["South Korea","Japan"],"07-"),
("Who won the Golden Glove in 2022?",["Emiliano Martínez"],"02-"),
("How many matches were played in 2026?",["104"],"01-"),
("When was VAR first used at a World Cup?",["VAR","first"],"03-"),
("Why was the 2022 World Cup held in winter?",["heat"],"02-"),
("Which team failed to qualify in 2018 for the first time since 1958?",["Italy"],"03-"),
("What was the biggest defeat ever suffered by a host nation?",["7–1"],"04-"),
("Who scored the fastest goal in World Cup history?",["Şükür"],"07-"),
("Which player was sent off in the 1990 final?",["Monzón"],"10-"),
("What is the plastic horn South African fans used?",["vuvuzela"],"05-"),
("Who scored five goals in one match against Cameroon?",["Salenko"],"09-"),
("Which stadium hosted the 2022 final?",["Lusail"],"02-"),
("Which stadium has hosted matches at three World Cups?",["Azteca"],"01-"),
("Why did FIFA ban goalkeepers from handling back-passes?",["back-pass"],"10-"),
("Who did Zidane headbutt?",["Materazzi"],"06-"),
("What is the restock threshold for Warehouse North?",["50 units"],"demo-warehouse"),
("How many units of Cable Z are in stock?",["300"],"demo-warehouse-a"),
("Which shipments need a signature on delivery?",["10kg"],"demo-policy"),
("How quickly must the ops team acknowledge a reorder alert?",["4 business hours"],"demo-policy"),
("Who won the 1986 World Cup?",["Argentina","1986","title"],"02-"),
]
N=["What is the refund policy?","How many days of annual leave do employees get?","Who is the CEO of the company?",
"What is the price of Widget X?","What is the warranty period on Bracket Set Y?"]
rows=[]
for q,exp,src in A:
    r=ask(q); main=r["answer"].split("Related sections:")[0]; c=r["citations"]; top=c[0]["source_path"].split("/")[-1] if c else ""
    refused="Nothing in the knowledge base" in main or "couldn't find" in main
    ok=all(e.lower() in main.lower() for e in exp) and top.startswith(src) and not refused
    in5=any(x["source_path"].split("/")[-1].startswith(src) for x in c)
    rows.append(["answerable",q,"; ".join(exp),"pass" if ok else ("refused" if refused else "wrong answer"),top,c[0]["title"] if c else "",c[0]["score"] if c else 0,in5])
for q in N:
    r=ask(q); m=r["answer"]; c=r["citations"]
    ok="Nothing in the knowledge base" in m or "couldn't find" in m
    rows.append(["not in documents",q,"should say it doesn't know","pass" if ok else "wrong answer",c[0]["source_path"].split("/")[-1] if c else "",c[0]["title"] if c else "",c[0]["score"] if c else 0,""])
with open("company_brain_results.csv","w",newline="",encoding="utf-8-sig") as f:
    w=csv.writer(f); w.writerow(["type","question","expected","result","top source","section","score","right document in top 5"]); w.writerows(rows)
p=lambda t:(sum(r[3]=="pass" for r in rows if r[0]==t),sum(r[0]==t for r in rows))
print("Answerable %d/%d"%p("answerable")," Not in documents %d/%d"%p("not in documents")," Total %d/%d"%(sum(r[3]=="pass" for r in rows),len(rows)))
print("Right document in top 5:",sum(r[7] is True for r in rows),"/",len(A))
for r in rows:
    if r[3]!="pass": print(r)
