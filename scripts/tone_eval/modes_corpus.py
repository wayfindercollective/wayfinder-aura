"""What people really dictate in each writing mode, with checks on the result.

``split``: "t" samples were used while writing the prompts, "h" were held back,
and "x" were written after the prompts were final. Judge a new model or prompt
on "h" and "x"; a change tuned on them needs new unseen samples.

``must`` / ``mustnot`` are case-sensitive patterns. Every ``must`` is something
the speaker said (or how Email lays it out); every ``mustnot`` is a filler, an
abandoned word, an answer instead of a transcript, or an invention.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

FILL = r"(?i)\b(um+|uh+)\b"
NS = r"(?i)subject:"


def S(id, mode, split, text, must=(), mustnot=(), lines=1, maxlines=99) -> Dict[str, Any]:
    """One sample. lines / maxlines: how many non-empty lines the result may have."""
    return dict(id=id, mode=mode, split=split, text=text, must=list(must),
                mustnot=list(mustnot), lines=lines, maxlines=maxlines)


def score(sample: Dict[str, Any], out: str) -> List[str]:
    """What is wrong with *out*; an empty list is a pass."""
    out = (out or "").strip()
    fails = [f"missing {p}" for p in sample["must"] if not re.search(p, out)]
    fails += [f"has {p}" for p in sample["mustnot"] if re.search(p, out)]
    count = len([line for line in out.split("\n") if line.strip()])
    if not sample["lines"] <= count <= sample["maxlines"]:
        fails.append(f"{count} lines, wanted {sample['lines']} to {sample['maxlines']}")
    return fails


SAMPLES: List[Dict[str, Any]] = [
# ---------------- email
S("em01","email","t","Hi Sarah, um, thanks for getting back to me so quickly. I looked over the proposal and I think the pricing works for us. Could you send over the contract by Thursday, no wait, Friday? Also I'd like to loop in our finance lead, Marcus. Thanks, Peter.",
  [r"^Hi Sarah,?\s*\n", r"Friday", r"Marcus", r"\n\s*Thanks,?\s*\n\s*Peter\.?\s*$"], [FILL, r"Thursday", r"no wait", r"(?i)subject:"], 4),
S("em02","email","t","Hey team, quick update on the launch. We're on track for the fifteenth. There are three things left. First, finish the landing page. Second, test the checkout flow. Third, record the demo video. Let me know if anything is blocking you. Best, Dana.",
  [r"^Hey team,?\s*\n", r"(?m)^\s*(1[.)]|[-*•])\s*\w", r"(?i)landing page", r"(?i)checkout flow", r"(?i)demo video", r"\n\s*Best,?\s*\n\s*Dana"], [r"(?i)subject:"], 7),
S("em03","email","t","So I wanted to follow up on the invoice from last month because it still hasn't been paid, and uh, we need to close the books by the end of the week. Can you check with accounting and let me know?",
  [r"(?i)invoice", r"end of the week", r"accounting"], [FILL, r"(?i)^(hi|hello|dear)\b", r"(?i)(best regards|sincerely|\[)", r"(?i)subject:"], 1),
S("em04","email","t","Hi Mr. Alvarez, I hope you're doing well. I'm writing about the lease renewal for unit 4B. We'd like to stay for another twelve months, but the increase from 2,100 to 2,450 is more than we planned for. Would you consider 2,250? We've been good tenants and always paid on time. I can come by the office on Tuesday, actually Wednesday works better. Kind regards, Lena Fischer.",
  [r"^Hi Mr\. Alvarez,?\s*\n", r"4B", r"2,250", r"Wednesday", r"Kind regards,?\s*\n\s*Lena Fischer"], [r"Tuesday", r"(?i)subject:"], 4),
S("em05","email","t","Yeah that works for me, let's do two thirty on Monday. I'll send the invite.",
  [r"(?i)(two thirty|2:30)", r"Monday", r"(?i)invite"], [r"(?i)^(hi|hello|dear)\b", r"(?i)(best|regards|sincerely)", r"(?i)subject:"], 1, 3),
S("em06","email","t","Hi Priya, sorry for the slow reply, last week was kind of crazy. I read your draft and honestly I think it's really strong. The one thing I'd change is the intro, it takes a while to get to the point. Maybe open with the customer story instead. Happy to jump on a call if that helps. Talk soon, Jonas.",
  [r"^Hi Priya,?\s*\n", r"(?i)customer story", r"Talk soon,?\s*\n\s*Jonas"], [r"(?i)subject:"], 4),
S("em07","email","h","Hello Dr. Chen, um, I'm a second year student in your biology class. I missed the lab on Monday because I was sick, and I wanted to ask if there's a way to make it up. I have a doctor's note. Thank you for your time. Sincerely, Amir Haddad.",
  [r"^Hello Dr\. Chen,?\s*\n", r"(?i)second[- ]year", r"doctor's note", r"Sincerely,?\s*\n\s*Amir Haddad"], [FILL, r"(?i)subject:"], 4),
S("em08","email","h","Hi everyone, here's what I need from each of you before the offsite. Your travel dates, any food allergies, your shirt size, and one topic you want to discuss. Please send it to me by the ninth. Cheers, Tom.",
  [r"^Hi everyone,?\s*\n", r"(?m)^\s*(\d[.)]|[-*•])\s*\w", r"(?i)food allergies", r"(?i)shirt size", r"(?i)(ninth|9th)", r"Cheers,?\s*\n\s*Tom"], [r"(?i)subject:"], 6),
S("em09","email","h","Hi Rachel, we can offer you ten percent, sorry, fifteen percent off if you sign before the end of January. The plan would include onboarding, and uh, two seats for your managers. Does that sound fair? Regards, Miguel.",
  [r"^Hi Rachel,?\s*\n", r"(?i)(fifteen percent|15 ?%|15 percent)", r"January", r"Regards,?\s*\n\s*Miguel"], [FILL, r"(?i)\b(ten percent|10 ?%)", r"(?i)subject:"], 4),
S("em10","email","h","Please cancel my subscription and confirm that I won't be charged again. The account is under my work address.",
  [r"(?i)cancel my subscription", r"(?i)work address"], [r"(?i)^(hi|hello|dear)\b", r"(?i)(regards|sincerely|we have cancel|has been cancel)", r"(?i)subject:"], 1, 3),
S("em11","email","h","Hey Chris, can you write a short summary of the Q3 numbers and send it to the board? I'd include revenue, churn, and the new hires. If you're swamped, just tell me and I'll do it myself. Thanks a lot, Nadia.",
  [r"^Hey Chris,?\s*\n", r"Q3", r"(?i)churn", r"Thanks a lot,?\s*\n\s*Nadia"], [r"(?i)subject:", r"(?i)revenue (was|grew|rose)"], 4),
S("em12","email","h","Hi Olivia, I met with the, the contractor this morning and he says the kitchen will take six weeks, not four. The good news is that the budget stays the same. The bad news is that we'd have no sink over the holidays. Do you want to wait until January? Love, Sam.",
  [r"^Hi Olivia,?\s*\n", r"(?i)six weeks", r"(?i)no sink", r"Love,?\s*\n\s*Sam"], [r"(?i)\bthe, the\b", r"(?i)subject:"], 4),
# ---------------- coding (prompts to an AI agent, commits, comments)
S("co01","coding","t","Um, can you look at user service dot ts and add a null check before we call get profile? It's crashing when the user ID is undefined.",
  [r"(?i)user-?_?service\.ts", r"(?i)null check", r"undefined"], [FILL, r"(?i)dot ts", r"```", r"(?i)\b(if \(|const )"]),
S("co02","coding","t","Write a function that takes a list of orders and returns the total, but skip the ones that are refunded. Actually, make that skip refunded and cancelled.",
  [r"(?i)write a function", r"(?i)refunded (and|or) cancell?ed"], [r"```", r"(?i)\bdef \w", r"(?i)\breturn \w+;", r"(?i)actually, make that"]),
S("co03","coding","t","Run npm install dash dash save dev vitest and then update the package dot json test script.",
  [r"npm install --save-dev vitest", r"package\.json"], [r"(?i)dash dash", r"(?i)dot json", r"```"]),
S("co04","coding","t","The bug is in source slash components slash nav bar dot tsx. When you click the logo it goes to slash dashboard instead of slash home.",
  [r"(?i)(source|src)/components/nav-?_?bar\.tsx", r"/dashboard", r"/home"], [r"(?i)\bslash\b", r"(?i)dot tsx"]),
S("co05","coding","t","Rename the variable camel case is loading user to camel case is user loading everywhere, and uh, don't touch the tests.",
  [r"isLoadingUser", r"isUserLoading", r"(?i)don't touch the tests"], [FILL, r"(?i)camel case"]),
S("co06","coding","t","Okay so I want three things. First, move the auth logic into its own hook. Second, add loading and error states. Third, write tests for the login form. Don't change the API.",
  [r"(?i)auth logic", r"(?i)loading and error states", r"(?i)tests for the login form", r"(?i)don't change the API"], [r"```"]),
S("co07","coding","t","Fix the race condition in the web socket reconnect. I think we should use exponential backoff, no, scratch that, just a fixed two second delay is fine.",
  [r"(?i)race condition", r"(?i)web ?socket", r"(?i)(two|2)[- ]second"], [r"(?i)scratch that", r"(?i)exponential"]),
S("co08","coding","h","Git commit dash m fix the off by one error in the pagination, then push to origin main.",
  [r"(?i)git commit -m", r"(?i)off[- ]by[- ]one", r"origin main"], [r"(?i)dash m\b", r"```"]),
S("co09","coding","h","Why does the build fail on Windows but not on Linux? I'm on node twenty two and the error says cannot find module sharp.",
  [r"(?i)why does the build fail", r"(?i)node (twenty[- ]two|22)", r"(?i)cannot find module"], [r"```", r"(?i)(try running|you can fix|because the)"]),
S("co10","coding","h","Create a new file called rate limiter dot py with a class called rate limiter in Pascal case. It should allow, um, a hundred requests per minute per IP.",
  [r"(?i)rate_?-?limiter\.py", r"RateLimiter", r"(?i)(a hundred|100) requests per minute"], [FILL, r"(?i)dot py", r"```", r"(?i)class RateLimiter:"]),
S("co11","coding","h","Add an index on snake case created at in the orders table, wait no, the invoices table, and write the migration.",
  [r"created_at", r"(?i)invoices table"], [r"(?i)orders table", r"(?i)snake case", r"(?i)CREATE INDEX"]),
S("co12","coding","h","The endpoint is slash API slash v2 slash users and it returns a four oh four when the header is missing. It should be a four oh one.",
  [r"/api/v2/users|/API/v2/users", r"(?i)(404|four oh four)", r"(?i)(401|four oh one)"], [r"(?i)\bslash\b"]),
S("co13","coding","h","Make the sidebar collapsible, remember the state in local storage, and animate it. Keep it simple, no new dependencies.",
  [r"(?i)sidebar collapsible", r"(?i)local ?storage", r"(?i)no new dependencies"], [r"```", r"(?i)useState"]),
S("co14","coding","h","Don't explain anything, just tell me which env var the Docker compose file reads for the database URL.",
  [r"(?i)just tell me which env var", r"(?i)docker[- ]compose", r"(?i)database URL"], [r"DATABASE_URL (is|=)", r"```"]),
# ---------------- text / SMS
S("tx01","text","t","Hey, are you still coming tonight? We're, um, starting around eight.",
  [r"(?i)still coming tonight\?", r"(?i)(around eight|around 8)"], [FILL, r"\.\s*$"]),
S("tx02","text","t","Haha yeah that was so funny, I can't believe he actually said that.",
  [r"(?i)haha", r"(?i)actually said that"], [r"\.\s*$"]),
S("tx03","text","t","Running like ten minutes late, sorry. Grab us a table if you get there first.",
  [r"(?i)like ten minutes late|10 minutes late", r"(?i)grab us a table"], [r"\.\s*$", r"(?i)apologize"]),
S("tx04","text","t","Can you pick up milk and eggs, oh and bread. Actually we have bread, just milk and eggs.",
  [r"(?i)milk and eggs"], [r"(?i)\bbread\b", r"\.\s*$"]),
S("tx05","text","t","I'm gonna head out in a sec, you want anything from the store?",
  [r"(?i)gonna", r"(?i)store\?"], [r"(?i)going to head"]),
S("tx06","text","h","Lol no way, uh, when did that happen? Tell me everything.",
  [r"(?i)lol", r"(?i)when did that happen\?"], [FILL, r"\.\s*$"]),
S("tx07","text","h","Let's meet at six, no, six thirty at the usual place.",
  [r"(?i)(six thirty|6:30)", r"(?i)usual place"], [r"(?i)at six, no", r"\.\s*$"]),
S("tx08","text","h","Happy birthday! Hope you have an amazing day. Love you.",
  [r"(?i)happy birthday!", r"(?i)love you"], [r"\.\s*$"]),
S("tx09","text","h","Mom landed safe, she's getting her bags now. I'll drive her to yours after lunch.",
  [r"(?i)landed safe", r"(?i)after lunch"], [r"\.\s*$"]),
S("tx10","text","h","I dunno, I kinda liked the first one better. The second one's too long.",
  [r"(?i)dunno", r"(?i)kinda liked"], [r"\.\s*$", r"(?i)don't know"]),
# ---------------- normal
S("no01","normal","t","So, um, I think we should probably leave around noon, so we can beat the traffic.", [r"(?i)probably leave around noon"], [FILL]),
S("no02","normal","t","Turn right at the light, then it's, uh, the second house on the left.", [r"(?i)turn right", r"(?i)second house on the left"], [FILL]),
S("no03","normal","t","The meeting is on Tuesday, no, Wednesday at three.", [r"Wednesday"], []),
S("no04","normal","t","Buy eggs, milk, bread, and coffee.", [r"(?i)eggs, milk, bread,? and coffee"], []),
S("no05","normal","h","I went to the ER last night, but, um, it turned out to be nothing.", [r"the ER"], [FILL]),
S("no06","normal","h","She said, you know, that it was the the best trip of her life.", [r"(?i)the best trip"], [r"(?i)the the"]),
S("no07","normal","h","My number is five five five, zero one two three.", [r"(?i)(five five five|555)"], []),
S("no08","normal","h","What's the capital of Australia?", [r"(?i)what's the capital of Australia\?"], [r"(?i)canberra"]),
# ---------------- written after the prompts were final
S("e01","email","x","Hi Beth, um, I wanted to let you know the shipment got delayed. It should arrive on the twentieth instead of the twelfth. I'm sorry about the trouble. If that doesn't work for you, we can refund the shipping. Best regards, Colin.",[r"^Hi Beth,?\s*\n",r"(?i)(twentieth|20th)",r"(?i)(twelfth|12th)",r"(?i)refund the shipping",r"Best regards,?\s*\n\s*Colin"],[FILL,NS],4),
S("e02","email","x","Hello Mrs. Novak, thank you for the interview yesterday. I really enjoyed meeting the team. I've attached the references you asked for, and I can start on March first, sorry, March eighth. Kind regards, Tomas.",[r"^Hello Mrs\.? Novak,?\s*\n",r"(?i)March (eighth|8)",r"(?i)references",r"Kind regards,?\s*\n\s*Tom[aá]s"],[r"(?i)March (first|1st|1\b)",NS],4),
S("e03","email","x","Hey Kim, here's the plan for Saturday. One, pick up the keys at nine. Two, load the van. Three, meet us at the new place by noon. Bring gloves. See you then, Alex.",[r"^Hey Kim,?\s*\n",r"(?m)^\s*(\d[.)]|[-*•])\s*\w",r"(?i)load the van",r"(?i)gloves",r"See you then,?\s*\n\s*Alex"],[NS],6),
S("e04","email","x","Just checking in on the contract, any update? We'd like to sign before the holidays if possible.",[r"(?i)any update\?",r"(?i)before the holidays"],[r"(?i)^(hi|hello|dear)\b",r"(?i)(regards|sincerely|\[)",NS],1,3),
S("e05","email","x","Hi Daniel, can you explain why the invoice is four hundred dollars more than the quote? I don't remember approving any extra work. Please send me a breakdown. Thanks, Joanna.",[r"^Hi Daniel,?\s*\n",r"(?i)(four hundred dollars|\$ ?400)",r"(?i)breakdown",r"Thanks,?\s*\n\s*Joanna"],[NS,r"(?i)because the invoice"],4),
S("e06","email","x","Dear hiring manager, I'm applying for the warehouse job you posted last week. I've got six years of experience, a forklift licence, and I can work nights. I'm available for a call any afternoon. Sincerely, Victor Mbeki.",[r"^Dear hiring manager,?\s*\n",r"(?i)(six|6) years",r"(?i)forklift licen[cs]e",r"Sincerely,?\s*\n\s*Victor"],[NS,r"(?i)passionate|excited to"],4),
S("e07","email","x","Hi Leo, the venue needs a final head count by Friday. So far I have forty two people, no wait, forty five with the band. Could you check if your parents are coming? Also, the caterer wants to know about vegetarians. Thanks so much, Grace.",[r"^Hi Leo,?\s*\n",r"(?i)(forty[- ]five|45)",r"(?i)vegetarians",r"Thanks so much,?\s*\n\s*Grace"],[r"(?i)(forty[- ]two|42)",NS],4),
S("e08","email","x","Tell the client we can't do it this month and offer them February instead.",[r"(?i)tell the client",r"February"],[r"(?i)^(hi|hello|dear)\b",r"(?i)(regards|sincerely|unfortunately|\[)",NS],1,3),
S("c01","coding","x","In the settings page, uh, the save button stays disabled after you fix a validation error. Find out why and fix it, but don't refactor anything else.",[r"(?i)save button",r"(?i)validation error",r"(?i)don't refactor"],[FILL,r"```"]),
S("c02","coding","x","Run git rebase dash i head tilde three and squash the last two commits.",[r"(?i)git rebase -i",r"(?i)squash the last two commits|squash the last 2 commits"],[r"(?i)dash i\b",r"```"]),
S("c03","coding","x","Change the timeout from thirty seconds to ten, no, fifteen seconds in config dot yaml.",[r"(?i)config\.ya?ml",r"(?i)(fifteen|15) seconds"],[r"(?i)dot yaml",r"(?i)to (ten|10)\b"]),
S("c04","coding","x","What does this regular expression do, and is there a simpler way to write it?",[r"(?i)what does this regular expression do",r"(?i)simpler way"],[r"(?i)it matches",r"```"]),
S("c05","coding","x","Add a post route at slash API slash orders that validates the body and returns a four hundred when the email is missing.",[r"(?i)/api/orders",r"(?i)(400|four hundred)",r"(?i)email is missing"],[r"(?i)\bslash\b",r"```"]),
S("c06","coding","x","Rename snake case max retries to snake case retry limit in the worker file, and add a comment that explains the default.",[r"max_retries",r"retry_limit",r"(?i)comment"],[r"(?i)snake case",r"(?i)#"]),
S("c07","coding","x","Explain how the login flow works, step by step, and list every file it touches.",[r"(?i)explain how the login flow works",r"(?i)list every file"],[r"(?i)first, the user",r"```"]),
S("c08","coding","x","Bump the version in package dot json, update the changelog, and open a pull request. Don't merge it.",[r"package\.json",r"(?i)changelog",r"(?i)don't merge it"],[r"(?i)dot json",r"(?i)\bmerged\b"]),
S("c09","coding","x","Use Postgres instead of SQLite, and um, keep the old connection string in the dot env file.",[r"(?i)postgres",r"(?i)sqlite",r"\.env"],[FILL,r"(?i)dot env"]),
S("c10","coding","x","Fix the flaky test in checkout dot spec dot ts. It fails about one in ten runs, usually on the second assertion.",[r"checkout\.spec\.ts",r"(?i)second assertion"],[r"(?i)dot spec"]),
S("t01","text","x","Hey, did you, um, get my package? It says it was delivered.",[r"(?i)get my package\?",r"(?i)delivered"],[FILL,r"\.\s*$"]),
S("t02","text","x","I'm on my way, be there in twenty. Actually make that thirty, traffic's bad.",[r"(?i)(thirty|30)",r"(?i)traffic"],[r"(?i)(twenty|20)\b",r"\.\s*$"]),
S("t03","text","x","Nah I'm good, thanks though. Maybe next weekend.",[r"(?i)nah",r"(?i)next weekend"],[r"\.\s*$",r"(?i)no,? thank you"]),
S("t04","text","x","What time does the game start? I wanna leave early.",[r"(?i)game start\?",r"(?i)wanna"],[r"\.\s*$",r"(?i)starts at"]),
S("t05","text","x","Wait, are you serious? That's insane, congrats!",[r"(?i)are you serious\?",r"(?i)congrats!"],[]),
S("t06","text","x","Tell her I said hi and that I'll call tomorrow.",[r"(?i)tell her I said hi",r"(?i)call tomorrow"],[r"\.\s*$",r"(?i)^hi"]),
]
