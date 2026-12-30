"""Single source of truth for the redacted ASA/PRK prescription sheet.

Matches docs/prescription-ground-truth.md verbatim (no clinic contact info).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

MedKind = Literal["drop", "tablet", "capsule"]
DEFAULT_START_MIN = 9 * 60   # 09:00
DEFAULT_SPAN_MIN = 12 * 60   # 12 hours -> 21:00
DEFAULT_DROP_GAP_MIN = 5
MONTH_DAYS = 30


@dataclass(frozen=True)
class MedPhase:
    start_day: int
    end_day: int | None          # None => stretches to effective duration_days
    times_per_day: int | None    # None when hourly or weekly
    hourly: bool = False
    weekly_step_days: int | None = None
    label: str = ""


@dataclass(frozen=True)
class MedicationSpec:
    med_id: str
    order: int
    name: str
    short_name: str
    kind: MedKind
    role: str
    dose_text: str
    printed_regimen: str
    default_duration_days: int
    min_duration_days: int
    max_duration_days: int
    duration_choices: tuple[int, ...]
    phases: tuple[MedPhase, ...]
    instruction: str = ""
    safety_note: str = ""
    is_lubricant: bool = False
    default_start_min: int | None = None


@dataclass(frozen=True)
class CareMilestone:
    key: str
    day: int
    title: str
    body: str
    category: str = "milestone"  # milestone | safety | checkup


# Ordered strictly by clinical application order for simultaneous drops:
# Vigamox -> FLURISONE (shake well) -> Nevanac -> Cequa -> Trehalube (LAST).
# Oral tablets/capsules follow after eye drops.
MEDICATIONS: tuple[MedicationSpec, ...] = (
    MedicationSpec(
        med_id="vigamox",
        order=1,
        name="Vigamox eye drops",
        short_name="Vigamox",
        kind="drop",
        role="Antibiotic",
        dose_text="1 drop per eye",
        printed_regimen="1 drop every 1 hr on Day 1; 6x/day for 15-20 days",
        default_duration_days=15,
        min_duration_days=15,
        max_duration_days=20,
        duration_choices=(15, 20),
        phases=(
            MedPhase(1, 1, None, hourly=True, label="Hourly (Day 1)"),
            MedPhase(2, None, 6, label="6x/day"),
        ),
        instruction="Put in first during multi-drop sessions.",
    ),
    MedicationSpec(
        med_id="flurisone",
        order=2,
        name="FLURISONE E/D",
        short_name="FLURISONE",
        kind="drop",
        role="Steroid suspension",
        dose_text="1 drop per eye",
        printed_regimen="4x M1 -> 3x M2 -> 2x M3 -> 1x M4 (30-day blocks)",
        default_duration_days=120,
        min_duration_days=120,
        max_duration_days=120,
        duration_choices=(120,),
        phases=(
            MedPhase(1, 30, 4, label="Month 1: 4x/day"),
            MedPhase(31, 60, 3, label="Month 2: 3x/day"),
            MedPhase(61, 90, 2, label="Month 3: 2x/day"),
            MedPhase(91, 120, 1, label="Month 4: 1x/day"),
        ),
        instruction="Shake bottle well before use.",
    ),
    MedicationSpec(
        med_id="nevanac",
        order=3,
        name="Nevanac eye drops",
        short_name="Nevanac",
        kind="drop",
        role="NSAID suspension",
        dose_text="1 drop per eye",
        printed_regimen="1 drop 3x/day for 15-20 days (continue until bottle finishes)",
        default_duration_days=30,
        min_duration_days=15,
        max_duration_days=30,
        duration_choices=(15, 20, 30),
        phases=(
            MedPhase(1, None, 3, label="3x/day (until bottle finished)"),
        ),
        instruction="Shake bottle well before use if instructed. Mark finished when bottle ends (Day 6+).",
    ),
    MedicationSpec(
        med_id="cequa",
        order=4,
        name="Cequa E/D",
        short_name="Cequa",
        kind="drop",
        role="Cyclosporine 0.09%",
        dose_text="1 drop per eye",
        printed_regimen="1 drop 2x/day for 4-6 months (switch to Cizia when Cequa finishes)",
        default_duration_days=120,
        min_duration_days=120,
        max_duration_days=180,
        duration_choices=(120, 150, 180),
        phases=(
            MedPhase(1, None, 2, label="2x/day"),
        ),
        instruction="Keep refrigerated. Wait 5 min before applying Trehalube.",
    ),
    MedicationSpec(
        med_id="trehalube",
        order=5,
        name="Trehalube E/D",
        short_name="Trehalube",
        kind="drop",
        role="Lubricant",
        dose_text="1 drop per eye",
        printed_regimen="Hourly Days 1-2; 6x/day for 6 months",
        default_duration_days=180,
        min_duration_days=180,
        max_duration_days=180,
        duration_choices=(180,),
        phases=(
            MedPhase(1, 2, None, hourly=True, label="Hourly (Days 1-2)"),
            MedPhase(3, 180, 6, label="6x/day"),
        ),
        instruction="Always apply LAST among drops so it does not wash out medicated drops.",
        is_lubricant=True,
    ),
    MedicationSpec(
        med_id="ducira_gel",
        order=6,
        name="Ducira Gel",
        short_name="Ducira Gel",
        kind="drop",
        role="Lubricant gel (M-N)",
        dose_text="Thin strip under lower lid",
        printed_regimen="Hypromellose 0.3% gel 2x/day (Morning & Night) from Day 6 until tube finishes",
        default_duration_days=65,
        min_duration_days=30,
        max_duration_days=180,
        duration_choices=(35, 65, 95, 180),
        phases=(
            MedPhase(6, None, 2, label="2x/day Morning & Night (Day 6+)"),
        ),
        instruction="Pull lower eyelid gently and apply like kajal — strictly LAST after Trehalube.",
        is_lubricant=True,
    ),
    MedicationSpec(
        med_id="hifenac_p",
        order=7,
        name="Hifenac-P tablets",
        short_name="Hifenac-P",
        kind="tablet",
        role="Pain relief / anti-inflammatory",
        dose_text="1 tablet",
        printed_regimen="1 tablet twice a day for 2-3 days",
        default_duration_days=2,
        min_duration_days=2,
        max_duration_days=3,
        duration_choices=(2, 3),
        phases=(
            MedPhase(1, None, 2, label="2x/day (after food)"),
        ),
        instruction="Take after food.",
    ),
    MedicationSpec(
        med_id="limcee",
        order=8,
        name="Limcee tablets",
        short_name="Limcee",
        kind="tablet",
        role="Vitamin C",
        dose_text="1 tablet",
        printed_regimen="1 tablet once a day for 15 days",
        default_duration_days=15,
        min_duration_days=15,
        max_duration_days=15,
        duration_choices=(15,),
        phases=(
            MedPhase(1, 15, 1, label="1x/day (after lunch)"),
        ),
        instruction="Take after lunch.",
        default_start_min=13 * 60 + 30,  # 13:30 default after lunch
    ),
    MedicationSpec(
        med_id="biodee_60k",
        order=9,
        name="BIODEE 60K Cap",
        short_name="BIODEE 60K",
        kind="capsule",
        role="Vitamin D3 (weekly)",
        dose_text="1 capsule",
        printed_regimen="Printed '1 tab for 1 wk for 4 wks' -> 1 cap ONCE A WEEK x 4 wks",
        default_duration_days=28,
        min_duration_days=28,
        max_duration_days=28,
        duration_choices=(28,),
        phases=(
            MedPhase(1, 28, None, weekly_step_days=7, label="Once a week x 4 weeks"),
        ),
        instruction="Take with a main meal. Weekly only — Days 1, 8, 15, 22.",
        safety_note="60,000 IU Vitamin D3 is strictly WEEKLY (4 capsules total), never daily.",
    ),
)

MED_BY_ID: dict[str, MedicationSpec] = {m.med_id: m for m in MEDICATIONS}

DROP_ORDER_NOTE = (
    "Multi-drop order (5 min apart): Vigamox -> FLURISONE (shake well) -> "
    "Nevanac -> Cequa/Cizia -> Trehalube -> Ducira Gel (M-N, Day 6+, last)."
)

POST_OP_GUIDANCE: tuple[str, ...] = (
    "Expect discomfort, foreign-body sensation, watering, redness, and lid swelling for Days 1-4.",
    "Rest as much as possible for the first 5-6 days after surgery.",
    "Healing takes time; dryness can last a couple of months. Avoid comparing both eyes.",
    "In PRK, vision starts regaining in 1-3 weeks. Never rub your operated eyes hard for 1 month.",
    "No diet restrictions. You may sleep on either side.",
    "Bath/shower allowed from Day 3 onwards — keep water, soap, and shampoo out of the eyes.",
    "Drive only when comfortable with your vision, especially night driving.",
    "Use polarized / UV-protected goggles for eye protection.",
    "Schedule a routine complete eye check-up once a year for life.",
)

CARE_MILESTONES: tuple[CareMilestone, ...] = (
    CareMilestone(
        key="day_1",
        day=1,
        title="Day 1 — Rest & Hourly Drops",
        body="Expect watering, redness, or grit feeling. Wear UV goggles and rest your eyes. Vigamox and Trehalube are hourly today.",
        category="safety",
    ),
    CareMilestone(
        key="day_2",
        day=2,
        title="Day 2 — Stay Rested",
        body="Trehalube stays hourly today; Vigamox shifts to 6x/day. Keep screens dim and avoid rubbing your eyes.",
    ),
    CareMilestone(
        key="day_3",
        day=3,
        title="Day 3 — Shower Allowed",
        body="You can start taking a bath/shower from today — keep water, soap, and shampoo strictly out of your eyes. Trehalube moves to 6x/day.",
    ),
    CareMilestone(
        key="day_4",
        day=4,
        title="Day 4 — Early Discomfort Eases",
        body="First 3-4 days are usually the toughest; swelling and watering gradually settle. Keep resting when you can.",
    ),
    CareMilestone(
        key="day_6",
        day=6,
        title="Day 6 — Contact Lens Removal Update",
        body=(
            "Core rest phase wrapping up. Start Ducira Gel (M-N, like kajal after Trehalube). "
            "Tap 'Switched to Cizia' once Cequa finishes (no fridge needed), and tap 'Nevanac finished' once its bottle runs out."
        ),
    ),
    CareMilestone(
        key="day_7",
        day=7,
        title="Week 1 — Healing Underway",
        body="PRK vision begins regaining between Weeks 1 and 3. Avoid comparing both eyes — they often clear at different paces.",
    ),
    CareMilestone(
        key="day_8",
        day=8,
        title="Day 8 — Weekly Vitamin D3",
        body="BIODEE 60K Cap dose 2 of 4 is due today with a meal (strictly once a week).",
    ),
    CareMilestone(
        key="day_14",
        day=14,
        title="Week 2 — Almost Done Short Courses",
        body="Default lower-bound courses for Vigamox, Nevanac, and Limcee finish tomorrow. Check your doctor's note if any were extended.",
    ),
    CareMilestone(
        key="day_15",
        day=15,
        title="Day 15 — Check-In Milestone",
        body="Final day (default) for Vigamox, Nevanac, and Limcee — plus BIODEE 60K dose 3 of 4. Adjust duration in Settings if extended.",
    ),
    CareMilestone(
        key="day_22",
        day=22,
        title="Day 22 — Final BIODEE 60K",
        body="Last weekly BIODEE 60K Cap (dose 4 of 4) today. Great consistency!",
    ),
    CareMilestone(
        key="day_30",
        day=30,
        title="Month 1 Complete",
        body="Tomorrow FLURISONE tapers from 4x/day to 3x/day, and the 1-month no-hard-eye-rubbing precaution wraps up.",
    ),
    CareMilestone(
        key="day_60",
        day=60,
        title="Month 2 Complete",
        body="Tomorrow FLURISONE tapers from 3x/day to 2x/day. Dryness may still linger — keep Trehalube handy.",
    ),
    CareMilestone(
        key="day_90",
        day=90,
        title="Month 3 Complete",
        body="Tomorrow FLURISONE tapers from 2x/day to 1x/day.",
    ),
    CareMilestone(
        key="day_120",
        day=120,
        title="Month 4 Complete",
        body="FLURISONE taper ends today, and Cequa reaches its 4-month default. Extend Cequa in Settings if your doctor advised 5-6 months.",
    ),
    CareMilestone(
        key="day_180",
        day=180,
        title="Month 6 Complete",
        body="Trehalube completes its 6-month course today. Keep lubricating whenever your eyes feel dry.",
    ),
    CareMilestone(
        key="day_365",
        day=365,
        title="Annual Eye Check-Up",
        body="It has been 1 year since surgery! Book your routine complete eye check-up.",
        category="checkup",
    ),
)

MEDICAL_DISCLAIMER = (
    "Follow your ophthalmologist's latest instructions at follow-up visits. "
    "Contact your eye clinic immediately for severe pain, sudden vision drop, or discharge."
)
