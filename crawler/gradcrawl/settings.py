import os

BOT_NAME = "gradcrawl"
SPIDER_MODULES = ["gradcrawl.spiders"]

# Set CRAWLER_USER_AGENT to a UA with your contact URL before crawling for real.
USER_AGENT = os.environ.get("CRAWLER_USER_AGENT") or "gradcrawl/0.1 (official-page discovery; low rate)"
ROBOTSTXT_OBEY = True

# One 10 s delay for every host covers the strictest robots Crawl-delay seen (UTSA, Rochester);
# Not randomized: Scrapy's default 0.5–1.5× jitter would undercut a 10 s Crawl-delay.
DOWNLOAD_DELAY = 10
RANDOMIZE_DOWNLOAD_DELAY = False
CONCURRENT_REQUESTS_PER_DOMAIN = 1
CONCURRENT_REQUESTS = 32  # many universities in parallel; each host still gets one request per 10 s
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 10

DEPTH_LIMIT = 4  # homepage → academics → college → department → PhD page
# Breadth-first, so shallow department pages come before deep detours (Scrapy's default is depth-first).
DEPTH_PRIORITY = 1
SCHEDULER_DISK_QUEUE = "scrapy.squeues.PickleFifoDiskQueue"
SCHEDULER_MEMORY_QUEUE = "scrapy.squeues.FifoMemoryQueue"
DOWNLOAD_TIMEOUT = 30
DOWNLOAD_MAXSIZE = 5 * 1024 * 1024
RETRY_TIMES = 2
COOKIES_ENABLED = False
TELNETCONSOLE_ENABLED = False

FEED_EXPORT_ENCODING = "utf-8"

# E1-02 trust boundaries (gradcrawl/trust.py). Runs before robots.txt so refused URLs cost no request.
DOWNLOADER_MIDDLEWARES = {"gradcrawl.trust.TrustMiddleware": 45}  # before offsite (50) and robots (100)
TRUST_MIN_INTERVAL = 10  # startup refuses delay settings below this floor
TRUST_MAX_REQUESTS_PER_HOST = 500
