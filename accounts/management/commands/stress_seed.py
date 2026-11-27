import random
import time
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test.utils import override_settings
from django.utils import timezone

from accounts.models import Skill
from ledger.services import deposit_to_client, get_client_wallet
from passes.services import purchase_passes
from jobs.services import post_job, place_bid, accept_bid, deliver, approve

User = get_user_model()

ORG_PREFIX = ["Nairobi", "Mombasa", "Kisumu", "Nakuru", "Eldoret", "Thika",
              "Malindi", "Kakamega", "Meru", "Embu", "Garissa", "Lamu",
              "Kisii", "Kericho", "Naivasha", "Machakos", "Nyeri", "Kitale",
              "Bungoma", "Voi", "Nanyuki", "Kajiado", "Narok", "Homa Bay"]
ORG_MID = ["Tech", "Digital", "Media", "Retail", "Logistics", "Studios",
           "Trading", "Foods", "Fashion", "Creative", "Consulting", "Motors",
           "Realty", "Health", "Education", "Agro", "Travel", "Sports",
           "Solar", "Fintech", "Data", "Cloud", "Labs", "Works"]
ORG_SUFFIX = ["Ltd", "Group", "Co.", "Inc", "Holdings", "Partners", "Enterprises"]

FIRST_NAMES = ["Jane", "John", "Mary", "Peter", "Grace", "David", "Sarah",
               "Paul", "Ann", "Kevin", "Faith", "Brian", "Mercy", "Mark",
               "Lucy", "Tom", "Joseph", "Esther", "Daniel", "Ruth",
               "Samuel", "Joy", "Michael", "Purity", "Victor", "Lydia",
               "George", "Beatrice", "Eric", "Naomi", "Isaac", "Wanjiku",
               "Kiptoo", "Akinyi", "Mutiso", "Njoroge", "Onyango"]
LAST_NAMES = ["Kamau", "Otieno", "Mwangi", "Ochieng", "Njoroge", "Wanjiru",
              "Ondiek", "Muthoni", "Kipchoge", "Atieno", "Mutua", "Karanja",
              "Wechuli", "Njeri", "Barasa", "Chebet", "Makori", "Oduya",
              "Wambui", "Cheruiyot", "Omondi", "Mbugua", "Kariuki"]
SWAHILI = ["ubuntu", "harambee", "safari", "karibu", "hakuna", "matata",
           "jambo", "asante", "twende", "poa", "sawa", "nzuri", "imara",
           "jasiri", "shujaa", "amani", "furaha", "neema", "baraka"]

# (title template, description template). {n} is generated ONCE per job so the
# title and description always agree.
JOB_TEMPLATES = [
    ("Write {n} blog posts on {topic}",
     "Need {n} well-researched blog posts about {topic}. Each 500-800 words. Original content only."),
    ("Design a logo for {biz}",
     "Looking for a modern, minimal logo for {biz}. Deliver as SVG + PNG."),
    ("Translate {n} pages to Swahili",
     "Translate {n} pages of content from English to Swahili. Accuracy matters."),
    ("Data entry - {n} rows",
     "Enter {n} rows of customer data into a spreadsheet. Follow the format exactly."),
    ("Instagram captions for {n} posts",
     "Write {n} engaging Instagram captions for a {industry} brand."),
    ("Video editing - {n} clips",
     "Edit {n} raw video clips into a single 3-minute highlight reel."),
    ("Product descriptions for {n} items",
     "Write {n} product descriptions for an e-commerce store. Short, punchy, SEO-friendly."),
    ("SEO audit for {biz}",
     "Run an SEO audit on {biz}'s website. Deliver a report with actionable fixes."),
    ("Social media strategy",
     "Create a 30-day content calendar and strategy for a {industry} business."),
    ("Voice-over for 2-minute explainer",
     "Record a warm, professional voice-over for a 2-minute explainer video."),
    ("Proofread {n}-page document",
     "Proofread {n} pages of business text. Fix grammar, spelling, and flow."),
    ("Draft {n} cold emails",
     "Write {n} cold outreach emails for a {industry} company."),
    ("Kuandika makala {n} kuhusu {topic}",
     "Tunahitaji makala {n} kuhusu {topic}. Kiswahili sanifu tu."),
    ("Build a landing page for {biz}",
     "Responsive one-page site for {biz} in the {industry} space. Figma or HTML."),
    ("Transcribe {n} audio files",
     "Transcribe {n} interviews (English/Swahili mix). Timestamps every 30 seconds."),
]

TOPICS = ["AI in Africa", "climate change", "Kenyan startups", "mobile money",
          "sustainable farming", "space exploration", "electric vehicles",
          "remote work", "fintech trends", "health tech", "digital banking",
          "e-commerce growth", "renewable energy", "agritech innovation"]

INDUSTRIES = ["retail", "fintech", "agritech", "travel", "fashion", "food",
              "logistics", "healthcare", "education", "real estate",
              "manufacturing", "hospitality"]

SKILL_POOL = ["copywriting", "web-design", "translation", "data-entry",
              "video-editing", "social-media", "voice-over", "seo",
              "graphic-design", "transcription", "proofreading",
              "email-marketing", "python", "javascript", "bookkeeping",
              "photography", "illustration", "research"]

BID_MESSAGES = [
    "I can deliver on time.",
    "Experienced in this area, happy to share samples.",
    "Available to start immediately.",
    "Sawa, naweza kufanya hii kazi vizuri.",
    "I have done 20+ similar jobs. Quality guaranteed.",
]


class Command(BaseCommand):
    help = "Stress-test seeder: clients, workers, jobs in every lifecycle state."

    def add_arguments(self, p):
        p.add_argument("--clients", type=int, default=50)
        p.add_argument("--workers", type=int, default=200)
        p.add_argument("--jobs", type=int, default=2000, help="Total jobs")
        p.add_argument("--deposit", type=int, default=500000,
                       help="KES deposited into each client wallet")
        p.add_argument("--passes-min", type=int, default=200)
        p.add_argument("--passes-max", type=int, default=1000)

        # Lifecycle mix. Whatever is left over becomes OPEN jobs (with bids).
        p.add_argument("--completed", type=float, default=0.35,
                       help="Share of jobs taken through approve()")
        p.add_argument("--delivered", type=float, default=0.10,
                       help="Share delivered but not yet approved")
        p.add_argument("--in-progress", type=float, default=0.15,
                       help="Share accepted but not delivered")
        p.add_argument("--max-bids", type=int, default=8,
                       help="Max bids placed on each OPEN job (0 = none)")
        p.add_argument("--no-history", action="store_true",
                       help="Only create open jobs, no bids/accept/deliver (fastest)")

        p.add_argument("--edge-cases", action="store_true",
                       help="Add weird jobs: huge text, unicode, extreme budgets, tiny deadlines")
        p.add_argument("--seed", type=int, default=None,
                       help="Random seed for reproducible data")
        p.add_argument("--no-fast-hash", action="store_true",
                       help="Use the real (slow) password hasher")
        p.add_argument("--force", action="store_true",
                       help="Allow running when DEBUG is False")
        p.add_argument("--out", type=str, default="demo_credentials.txt")

    # ------------------------------------------------------------------
    def handle(self, *args, **o):
        if not settings.DEBUG and not o["force"]:
            raise CommandError("DEBUG is False. Refusing to seed. Use --force if you are SURE.")

        if o["seed"] is not None:
            random.seed(o["seed"])

        mix = o["completed"] + o["delivered"] + o["in_progress"]
        if mix > 1:
            raise CommandError("completed + delivered + in-progress must be <= 1.0")

        self.o = o
        self.tag = timezone.now().strftime("%m%d%H%M%S")  # unique per run -> safe to re-run
        self.stats = Counter()
        self.errors = Counter()
        self.used_phones = set(User.objects.values_list("phone", flat=True))
        self.used_ids = set()
        self.creds = []

        t0 = time.time()
        self.stdout.write(self.style.WARNING(
            f"Seed run {self.tag}: {o['clients']} clients, {o['workers']} workers, "
            f"{o['jobs']} jobs, deposit {o['deposit']}"))

        if o["no_fast_hash"]:
            self._run(t0)
        else:
            # PBKDF2 is deliberately slow (~0.2s per user). MD5 makes seeding fast.
            # Django upgrades the hash to the real one on first login.
            with override_settings(PASSWORD_HASHERS=[
                    "django.contrib.auth.hashers.MD5PasswordHasher"]):
                self._run(t0)

    def _run(self, t0):
        o = self.o
        self._ensure_skills()
        skills = list(Skill.objects.all())

        self.stdout.write("Creating clients...")
        clients = []
        for i in range(o["clients"]):
            u = self._safe(self._make_client, i, label="client")
            if u:
                clients.append(u)

        self.stdout.write("Creating workers...")
        workers = []
        by_skill = defaultdict(list)
        for i in range(o["workers"]):
            res = self._safe(self._make_worker, i, skills, label="worker")
            if res:
                user, skill_ids = res
                workers.append(user)
                for sid in skill_ids:
                    by_skill[sid].append(user)

        if not clients or not workers:
            raise CommandError("No clients or workers were created. See errors above.")

        self.stdout.write(f"Creating {o['jobs']} jobs...")
        for i in range(o["jobs"]):
            client = random.choice(clients)
            self._one_job(client, skills, by_skill, i)
            if (i + 1) % 100 == 0:
                self.stdout.write(f"  {i + 1}/{o['jobs']}  {time.time() - t0:.0f}s")

        if o["edge_cases"]:
            self.stdout.write("Creating edge-case jobs...")
            for i in range(25):
                self._edge_job(random.choice(clients), skills, i)

        self._write_creds()
        self._report(t0)

    # ------------------------------------------------------------------
    def _safe(self, fn, *a, label=""):
        """Run in its own transaction, count failures by message instead of hiding them."""
        try:
            with transaction.atomic():
                return fn(*a)
        except Exception as e:
            self.errors[f"{label}: {type(e).__name__}: {str(e)[:90]}"] += 1
            return None

    def _ensure_skills(self):
        for name in SKILL_POOL:
            Skill.objects.get_or_create(name=name)

    def _unique_phone(self):
        for _ in range(50):
            ph = f"+2547{random.randint(10000000, 99999999)}"
            if ph not in self.used_phones:
                self.used_phones.add(ph)
                return ph
        raise RuntimeError("could not generate unique phone")

    def _unique_id_number(self):
        for _ in range(50):
            n = str(random.randint(10000000, 39999999))
            if n not in self.used_ids:
                self.used_ids.add(n)
                return n
        raise RuntimeError("could not generate unique id number")

    # ------------------------------------------------------------------
    def _make_client(self, idx):
        org = f"{random.choice(ORG_PREFIX)} {random.choice(ORG_MID)} {random.choice(ORG_SUFFIX)}"
        username = f"c{self.tag}_{idx:05d}"
        password = "Demo1234!"
        phone = self._unique_phone()
        email = f"{username}@demo.mojo.local"

        user = User.objects.create_user(
            username=username, password=password, role="client",
            phone=phone, email=email, is_verified=True)
        cp = user.client_profile
        cp.business_name = org
        cp.save()

        wallet = get_client_wallet(user)
        deposit_to_client(wallet.id, Decimal(self.o["deposit"]),
                          reference=f"seed:{self.tag}:deposit:{user.id}")
        self.creds.append(("client", username, password, email, phone))
        self.stats["clients"] += 1
        return user

    def _make_worker(self, idx, skills):
        username = f"w{self.tag}_{idx:05d}"
        password = "Demo1234!"
        phone = self._unique_phone()
        email = f"{username}@demo.mojo.local"

        user = User.objects.create_user(
            username=username, password=password, role="worker",
            phone=phone, email=email, is_verified=True)
        wp = user.worker_profile
        wp.level = random.choices([1, 2, 3, 4], weights=[50, 30, 15, 5])[0]
        wp.accuracy_score = Decimal(random.randint(70, 99))
        wp.avg_rating = Decimal(random.randint(30, 50)) / 10
        wp.completion_rate = Decimal(random.randint(70, 100))
        wp.completed_jobs = random.randint(0, 30)
        wp.full_name = f"{random.choice(FIRST_NAMES)} {random.choice(LAST_NAMES)}"
        wp.id_number = self._unique_id_number()
        wp.mpesa_number = phone
        wp.save()

        chosen = random.sample(skills, k=min(random.randint(1, 4), len(skills)))
        wp.skills.set(chosen)

        purchase_passes(user, random.randint(self.o["passes_min"], self.o["passes_max"]),
                        reference=f"seed:{self.tag}:passes:{user.id}")
        self.creds.append(("worker", username, password, email, phone))
        self.stats["workers"] += 1
        return user, [s.id for s in chosen]

    # ------------------------------------------------------------------
    def _job_params(self, client):
        tt, dt = random.choice(JOB_TEMPLATES)
        ctx = dict(n=random.randint(3, 40),
                   topic=random.choice(TOPICS),
                   biz=client.client_profile.business_name,
                   industry=random.choice(INDUSTRIES))
        bmin = random.randint(500, 1500)
        bmax = bmin + random.randint(0, 6000)
        return dict(
            title=tt.format(**ctx),
            description=dt.format(**ctx),
            deadline=timezone.now() + timedelta(days=random.randint(3, 45)),
            budget_min=str(bmin),
            budget_max=str(bmax),
        )

    def _pick_worker(self, skill, by_skill):
        pool = by_skill.get(skill.id)
        return random.choice(pool) if pool else None

    def _one_job(self, client, skills, by_skill, idx):
        o = self.o
        skill = random.choice(skills)
        params = self._job_params(client)

        if o["no_history"]:
            self._safe(self._open_job, client, skill, params, by_skill, 0, label="open job")
            return

        r = random.random()
        c, d, p = o["completed"], o["delivered"], o["in_progress"]
        if r < c:
            self._safe(self._lifecycle, client, skill, params, by_skill, "completed",
                       label="completed job")
        elif r < c + d:
            self._safe(self._lifecycle, client, skill, params, by_skill, "delivered",
                       label="delivered job")
        elif r < c + d + p:
            self._safe(self._lifecycle, client, skill, params, by_skill, "in_progress",
                       label="in-progress job")
        else:
            nbids = random.randint(0, o["max_bids"])
            self._safe(self._open_job, client, skill, params, by_skill, nbids,
                       label="open job")

    def _post(self, client, skill, params):
        return post_job(client, min_level=1, required_skill_ids=[skill.id], **params)

    def _bid(self, worker, job, params):
        return place_bid(
            worker, job.id,
            price=str(random.randint(int(params["budget_min"]), int(params["budget_max"]))),
            delivery_days=random.randint(1, 14),
            message=random.choice(BID_MESSAGES))

    def _open_job(self, client, skill, params, by_skill, nbids):
        job = self._post(client, skill, params)
        self.stats["jobs_open"] += 1
        pool = list(by_skill.get(skill.id, []))
        random.shuffle(pool)
        for w in pool[:nbids]:
            try:
                with transaction.atomic():
                    self._bid(w, job, params)
                self.stats["bids"] += 1
            except Exception as e:
                self.errors[f"bid: {type(e).__name__}: {str(e)[:90]}"] += 1

    def _lifecycle(self, client, skill, params, by_skill, upto):
        worker = self._pick_worker(skill, by_skill)
        if worker is None:
            raise RuntimeError("no worker has this skill")
        job = self._post(client, skill, params)
        bid = self._bid(worker, job, params)
        self.stats["bids"] += 1
        accept_bid(client, job.id, bid.id)
        if upto == "in_progress":
            self.stats["jobs_in_progress"] += 1
            return
        deliver(job.id, worker, delivery_text="Done. Files attached.")
        if upto == "delivered":
            self.stats["jobs_delivered"] += 1
            return
        approve(job.id, client)
        self.stats["jobs_completed"] += 1

    # ------------------------------------------------------------------
    def _edge_job(self, client, skills, i):
        """Boundary and ugly input. Failures here are INFORMATION, check the report."""
        skill = random.choice(skills)
        cases = [
            dict(title="A" * 200, description="short"),
            dict(title="x", description="B" * 20000),
            dict(title="Kazi ya kuandika \u2013 \u00e9\u00e8\u00fc \u4e2d\u6587 \U0001F680",
                 description="Unicode test \u2713 \u20ac \u00a3 \u0645\u0631\u062d\u0628\u0627"),
            dict(title="<script>alert(1)</script>", description="'; DROP TABLE jobs;--"),
            dict(title="Tiny budget", description="x", budget_min="1", budget_max="1"),
            dict(title="Huge budget", description="x", budget_min="900000", budget_max="1000000"),
            dict(title="Deadline in 1 hour", description="x",
                 deadline=timezone.now() + timedelta(hours=1)),
            dict(title="Deadline in 3 years", description="x",
                 deadline=timezone.now() + timedelta(days=1095)),
            dict(title="Min > max budget", description="x", budget_min="5000", budget_max="100"),
        ]
        case = cases[i % len(cases)]
        params = self._job_params(client)
        params.update(case)
        self._safe(self._post, client, skill, params, label=f"edge[{i % len(cases)}] {case['title'][:20]}")
        self.stats["edge_attempts"] += 1

    # ------------------------------------------------------------------
    def _write_creds(self):
        out = Path(self.o["out"])
        with open(out, "w", encoding="utf-8") as f:
            f.write("# Mojo demo credentials (DO NOT COMMIT - add to .gitignore)\n")
            f.write(f"# Generated: {timezone.now().isoformat()}  run={self.tag}\n")
            f.write("# Format: role | username | password | email | phone\n\n")
            for row in self.creds:
                f.write(" | ".join(row) + "\n")
        self.out_path = out

    def _report(self, t0):
        el = time.time() - t0
        self.stdout.write(self.style.SUCCESS(f"\nDone in {el:.1f}s"))
        for k, v in sorted(self.stats.items()):
            self.stdout.write(f"  {k:<18} {v}")
        total_jobs = sum(v for k, v in self.stats.items() if k.startswith("jobs_"))
        if el > 0:
            self.stdout.write(f"  jobs/sec           {total_jobs / el:.1f}")
        if self.errors:
            self.stdout.write(self.style.WARNING("\nFailures (grouped):"))
            for msg, n in self.errors.most_common():
                self.stdout.write(f"  {n:>5} x {msg}")
        self.stdout.write(f"\nCredentials: {self.out_path.resolve()}")