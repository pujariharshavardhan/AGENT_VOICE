# QA corpus: (domain, [utterances in one session], expectations per utterance)
# expectation: dict(tool=..., notool=True, has=[substrings, case-insensitive], lacks=[...], agent=...)
C = []


def add(domain, *turns):
    C.append((domain, list(turns)))


T = lambda u, **e: (u, e)

# ---------------- greetings & small talk
for u, e in [
    ("hi", dict(notool=True, has=["hi"])),
    ("Hello ARIA", dict(notool=True)),
    ("good morning", dict(notool=True, has=["morning"])),
    ("good evening aria", dict(notool=True)),
    ("hey there", dict(notool=True)),
    ("thanks", dict(notool=True)),
    ("thank you so much, that was helpful", dict(notool=True)),
    ("how are you?", dict(notool=True)),
    ("how's it going", dict(notool=True)),
    ("who are you?", dict(notool=True, has=["aria"])),
    ("what can you do?", dict(notool=True)),
    ("tell me a joke", dict(notool=True)),
    ("bye", dict(notool=True)),
    ("good night", dict(notool=True)),
    ("you're awesome", dict(notool=True)),
    ("what's your name", dict(notool=True, has=["aria"])),
    ("I'm feeling a bit stressed today", dict(notool=True)),
    ("ok", dict(notool=True)),
    ("sorry", dict(notool=True)),
    ("nice to meet you", dict(notool=True)),
]:
    add("smalltalk", T(u, **e))

# ---------------- general knowledge
for u, e in [
    ("What is the capital of Australia?", dict(tool="web.answer", has=["canberra"], lead=["canberra"])),
    ("What is the capital of France?", dict(tool="web.answer", has=["paris"])),
    ("What's the capital of Japan", dict(tool="web.answer", has=["tokyo"])),
    ("How tall is Mount Everest?", dict(tool="web.answer", has=["8,8"])),
    ("Who wrote Pride and Prejudice?", dict(has=["austen"])),
    ("Who invented the telephone?", dict(has=["bell"])),
    ("When did India get independence?", dict(has=["1947"])),
    ("What is the population of India?", dict(tool="web.answer", has=["billion"])),
    ("How far is the moon from earth?", dict(tool="web.answer", has=["km"])),
    ("What is the largest planet in the solar system?", dict(has=["jupiter"])),
    ("What is the boiling point of water?", dict(has=["100"])),
    ("Who is the prime minister of India?", dict(has=["modi"])),
    ("Who is Narendra Modi?", dict(tool="knowledge.entity", has=["prime minister"])),
    ("Who is Sachin Tendulkar", dict(tool="knowledge.entity", has=["cricket"])),
    ("Who was Albert Einstein?", dict(tool="knowledge.entity", has=["physicist"])),
    ("Tell me about the Eiffel Tower", dict(tool="knowledge.entity", has=["paris"])),
    ("What is photosynthesis?", dict(has=["light"])),
    ("What is a black hole?", dict(has=["gravity"])),
    ("Tell me about quantum computing", dict(tool="knowledge.entity", has=["quantum"])),
    ("Who is Virat Kohli", dict(tool="knowledge.entity", has=["cricket"])),
    ("Who founded Microsoft?", dict(has=["gates"])),
    ("What is the speed of light?", dict(has=["299"])),
    ("Who is Elon Musk", dict(tool="knowledge.entity", has=["tesla"])),
    ("What is Python?", dict(has=["programming"])),
    ("Who is Shah Rukh Khan", dict(tool="knowledge.entity", has=["actor"])),
    ("What is the tallest building in the world?", dict(has=["burj"])),
    ("Who painted the Mona Lisa?", dict(has=["leonardo"])),
    ("What is Mercury?", dict(tool="knowledge.entity")),
]:
    add("knowledge", T(u, **e))

# ---------------- how-to
for u, e in [
    ("How do I boil an egg?", dict(tool="web.answer", has=["water"])),
    ("How to make tea", dict(tool="web.answer")),
    ("How do I reset my router?", dict(tool="web.answer")),
    ("How do I tie a tie", dict(tool="web.answer")),
    ("how to learn python fast", dict(tool="web.answer")),
    ("How do I take a screenshot on Windows?", dict(tool="web.answer", has=["print"])),
]:
    add("howto", T(u, **e))

# ---------------- math
for u, e in [
    ("What is 25 times 4?", dict(notool=True, has=["100"])),
    ("what's 12 * 12", dict(notool=True, has=["144"])),
    ("calculate 1500 / 3", dict(notool=True, has=["500"])),
    ("What is 15% of 200?", dict(notool=True, has=["30"])),
    ("what is 2 to the power of 10", dict(notool=True, has=["1,024"])),
    ("What is the square root of 144?", dict(notool=True, has=["12"])),
    ("what is 7 plus 8", dict(notool=True, has=["15"])),
    ("100 divided by 7", dict(notool=True, has=["14.28"])),
    ("what is 3.5 + 2.25", dict(notool=True, has=["5.75"])),
    ("what's 1000 minus 1", dict(notool=True, has=["999"])),
]:
    add("math", T(u, **e))

# ---------------- translations
for u, e in [
    ("Translate hello to Hindi", dict(has=["नमस्ते"])),
    ("How do you say thank you in French?", dict(has=["merci"])),
    ("translate good morning into Spanish", dict(has=["buenos"])),
    ("What is water in Hindi", dict(has=["पानी"])),
]:
    add("translate", T(u, **e))

# ---------------- definitions
for u, e in [
    ("Define serendipity", dict(tool="dictionary.define", has=["serendipity"])),
    ("What does ephemeral mean?", dict(tool="dictionary.define", has=["ephemeral"])),
    ("meaning of ubiquitous", dict(tool="dictionary.define", has=["ubiquitous"])),
    ("definition of resilience", dict(tool="dictionary.define")),
    ("what's the meaning of the word nostalgia", dict(tool="dictionary.define", has=["nostalgia"])),
]:
    add("define", T(u, **e))

# ---------------- weather
for u, e in [
    ("What's the weather in Bengaluru?", dict(tool="weather.current", has=["bengaluru"])),
    ("weather in new delhi tomorrow", dict(tool="weather.current", has=["delhi", "tomorrow"])),
    ("Weather in Mumbai", dict(tool="weather.current", has=["mumbai"])),
    ("Is it raining in Chennai?", dict(tool="weather.current", has=["chennai"])),
    ("how hot is it in Jaipur today", dict(tool="weather.current", has=["jaipur"])),
    ("What's the temperature in London right now", dict(tool="weather.current", has=["london"])),
    ("Tokyo weather", dict(tool="weather.current", has=["tokyo"])),
    ("weather forecast for New York this weekend", dict(tool="weather.current", has=["new york"])),
    ("Will it rain in Kolkata tomorrow?", dict(tool="weather.current", has=["kolkata"])),
    ("what's the weather like", dict(tool="weather.current")),
    ("weather in hyderabad?", dict(tool="weather.current", has=["hyderabad"])),
    ("How cold is it in Shimla", dict(tool="weather.current", has=["shimla"])),
]:
    add("weather", T(u, **e))

# ---------------- news
for u, e in [
    ("Latest news on ISRO", dict(tool="news.search", has=["isro"])),
    ("What's in the news today?", dict(tool="news.search")),
    ("headlines", dict(tool="news.search")),
    ("news about cricket", dict(tool="news.search")),
    ("latest tech news", dict(tool="news.search")),
    ("any updates on the stock market", dict(tool="news.search")),
    ("What's happening in the world", dict(tool="news.search")),
]:
    add("news", T(u, **e))

# ---------------- people/places/things with photos
for u, e in [
    ("Who is Narendra Modi? Show his photo", dict(tool="knowledge.entity", card="entity")),
    ("Show me photos of the Taj Mahal", dict(tool="images.search", card="images")),
    ("show me a picture of Virat Kohli", dict(tool="knowledge.entity", card="entity")),
    ("pictures of golden retrievers", dict(tool="images.search")),
    ("Show me the Golden Gate Bridge", dict(tool="knowledge.entity")),
    ("I want Narendra Modi description in this photo page only", dict(tool="knowledge.entity")),
    ("Tell me about Mumbai", dict(tool="knowledge.entity", has=["mumbai"])),
    ("Who is Michael Jordan", dict(tool="knowledge.entity", has=["basketball"])),
    ("Tell me about Apple", dict(tool="knowledge.entity")),
    ("Who is Amitabh Bachchan", dict(tool="knowledge.entity", has=["actor"])),
]:
    add("entity", T(u, **e))

# ---------------- code requests
for u, e in [
    ("Write a python function to reverse a string", dict(notool=True)),
    ("Can you write code for a todo app in React", dict(notool=True)),
    ("Fix this bug: TypeError: 'NoneType' object is not subscriptable", dict()),
    ("explain what a REST API is", dict()),
]:
    add("code", T(u, **e))

# ---------------- run code
add("runcode", T("run this\n```python\nprint(2+3)\n```", tool="code.run"))
add("runcode", T("execute this code ```js\nconsole.log('hi')\n```", tool="code.run"))

# ---------------- browser / host
for u, e in [
    ("Open YouTube", dict(tool="chrome.open")),
    ("Open notepad", dict(tool="apps.open")),
    ("Go to github.com", dict(tool="chrome.open")),
    ("Open YouTube and play lofi music", dict(tool="media.youtube")),
    ("Play Arijit Singh songs", dict(tool="media.youtube")),
    ("Directions to Bangalore airport", dict(tool="chrome.open")),
    ("Search amazon for wireless earbuds and show the top 3", dict(tool="browser.task")),
    ("open calculator", dict(tool="apps.open")),
    ("Read https://en.wikipedia.org/wiki/Jarvis and summarise it", dict(tool="web.read")),
    ("search the web for best laptops under 50000", dict(tool="web.search")),
    ("Open gmail", dict(tool="chrome.open")),
    ("open settings", dict(tool="apps.open")),
]:
    add("browser", T(u, **e))

# ---------------- image generation
for u, e in [
    ("Generate an image of a futuristic city at night", dict(tool="image.generate", card="image")),
    ("Draw a logo for a coffee shop called Byte", dict(tool="image.generate")),
    ("create a picture of a cat wearing sunglasses", dict(tool="image.generate")),
    ("make me a wallpaper of mountains at sunset", dict(tool="image.generate")),
]:
    add("imagegen", T(u, **e))

# ---------------- timers/reminders
for u, e in [
    ("Set a timer for 5 minutes", dict(tool="timers.set", has=["5 minutes"])),
    ("set a 10 minute timer for pasta", dict(tool="timers.set", has=["pasta"])),
    ("timer for 30 seconds", dict(tool="timers.set")),
    ("Remind me to call mom at 6 pm", dict(tool="reminders.set", has=["6"])),
    ("remind me tomorrow to pay the electricity bill", dict(tool="reminders.set")),
    ("What time is it?", dict(tool="time.now")),
    ("what's the date today", dict(tool="time.now")),
    ("set an alarm for 7 am", dict(tool="reminders.set")),
    ("set a timer for 2 hours", dict(tool="timers.set", has=["2 hours"])),
    ("set a timer for 45 minutes", dict(tool="timers.set", has=["45"])),
]:
    add("timers", T(u, **e))

# ---------------- calendar
for u, e in [
    ("What's my first meeting tomorrow?", dict(tool="calendar.read")),
    ("What's on my calendar today", dict(tool="calendar.read")),
    ("Am I free on Friday?", dict(tool="calendar.read")),
    ("What meetings do I have tomorrow", dict(tool="calendar.read")),
    ("Brief me", dict(tool="brief.get")),
]:
    add("calendar", T(u, **e))

# ---------------- email/approvals
add("email", T("Send Priya the comparison and flag the cure period.", tool="mail.send"),
    T("yes, go ahead", tool="mail.send", has=["sent"]))
add("email", T("Draft an email to Priya saying I'll be late tomorrow", tool="mail.draft"))
add("email", T("Delete /team/tmp/scratch.txt", tool="files.delete"))
add("email", T("Book the same place as last time", tool="bookings.create"), T("no, cancel", notool=True))
add("email", T("Post the summary to #platform", tool="chat.post"))

# ---------------- memory
add("memory", T("Remember that my manager is Kavya", notool=True, has=["kavya"]),
    T("Who is my manager?", has=["kavya"]))
add("memory", T("remember that my favourite colour is blue", notool=True), T("what do you know about me", notool=True))
add("memory", T("Remember my birthday is on 12 March", notool=True, has=["12 march"]))
add("memory", T("Note that I prefer window seats", notool=True))
add("memory", T("my name is Harsha", notool=True))
add("memory", T("call me boss", notool=True))

# ---------------- personalization
add("personal", T("Switch to focus mode", tool="home.scene"), T("undo", tool="tools.undo_last"))
add("personal", T("turn off the lights", tool="home.scene"))
add("personal", T("What's my name?", notool=True))

# ---------------- multi-turn follow-ups
add("followup", T("What's the weather in Bengaluru?", tool="weather.current"),
    T("and in Mumbai?", tool="weather.current", has=["mumbai"]),
    T("what about tomorrow?", tool="weather.current", has=["mumbai"]))
add("followup", T("Who is Narendra Modi?", tool="knowledge.entity"),
    T("tell me more", has=["modi"]),
    T("how old is he?", has=["76"]))
add("followup", T("Who is Barack Obama?", tool="knowledge.entity"),
    T("what about his wife?", has=["michelle"]))
add("followup", T("Tell me about the Taj Mahal", tool="knowledge.entity"),
    T("show me photos of it", tool="images.search", has=["taj"]),
    T("where is it?", has=["agra"]))
add("followup", T("Latest news on ISRO", tool="news.search"),
    T("and on NASA?", tool="news.search", has=["nasa"]))
add("followup", T("Define serendipity", tool="dictionary.define"),
    T("and ephemeral?", tool="dictionary.define", has=["ephemeral"]))
add("followup", T("Who is Sundar Pichai?", tool="knowledge.entity"),
    T("where was he born?", has=["madurai"]))
add("followup", T("Tell me about Paris", tool="knowledge.entity"),
    T("what's the weather there?", tool="weather.current", has=["paris"]))
add("followup", T("Convert 100 dollars to rupees", tool="currency.convert"),
    T("and to euros?", tool="currency.convert", has=["eur"]))
add("followup", T("Who is the CEO of Tesla?", has=["musk"]),
    T("show me his photo", tool="knowledge.entity", has=["musk"]))

# ---------------- currency / misc utilities
for u, e in [
    ("Convert 100 dollars to rupees", dict(tool="currency.convert", has=["inr"])),
    ("how much is 50 euros in rupees", dict(tool="currency.convert")),
    ("1 usd to inr", dict(tool="currency.convert")),
]:
    add("utilities", T(u, **e))

# ---------------- extra follow-up chains added after the baseline (reported separately)
add("followup2", T("What's the capital of France?", tool="web.answer", has=["paris"]),
    T("and Japan?", tool="web.answer", has=["tokyo"]))
add("followup2", T("Translate hello to Hindi", tool="translate.text"),
    T("and in French?", tool="translate.text", has=["bonjour"]))
add("followup2", T("Tell me about Mumbai", tool="knowledge.entity"), T("tell me more", notool=True))
add("followup2", T("weather in Atlantis", tool="weather.current"),
    T("and in Chennai?", tool="weather.current", has=["chennai"]))
add("followup2", T("Who is Barack Obama?", tool="knowledge.entity"), T("how old is he?", has=["65"]),
    T("and set a timer for 2 minutes", tool="timers.set"))
add("followup2", T("Tell me about the Eiffel Tower", tool="knowledge.entity"),
    T("how tall is it?", has=["metres"]), T("what's the weather there?", tool="weather.current", has=["paris"]))
