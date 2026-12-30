# Prescription Ground Truth — Advanced Surface Ablation (PRK)

> **Source:** Printed clinic medication sheet titled **"MEDICATION SHEET FOR ADVANCED SURFACE ABLATION — SMART PULSE TECHNOLOGY"** *(clinic name, street address, phone number, and original photo intentionally omitted/redacted for public repository privacy).*
>
> **Medical Disclaimer:** This document powers **Hana Drops** reminder defaults only. It is not medical advice. Always follow your ophthalmologist's latest instructions at follow-up visits and contact your eye clinic immediately for severe pain, sudden vision loss, discharge, or worsening redness.

---

## 1. Verbatim Medication List & Interpreted Rules

| # | Printed Medication Name | Category | Printed Regimen (Verbatim) | Structured Default Schedule (Hana Drops) | Duration / Total |
| :- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Vigamox eye drops** | Eye drop (antibiotic) | `1 drop every 1 hour on the 1st day` / `1 drop every 6 times a day for 15-20 days` *(printed typo: "every 6 times")* | **Day 1:** hourly across 12h (13 doses). **Days 2–15:** 6×/day *(lower bound default; editable up to 20 days)* | **15 days** *(range 15–20d)* |
| 2 | **FLURISONE E/D** | Eye drop (steroid suspension) | `1 drop 4 times a day for 1st month` / `1 drop 3 times day for 2nd month` / `1 drop 2 times a day for 3rd month` / `1 drop 1 time a day for 4th month` | **Days 1–30:** 4×/day · **Days 31–60:** 3×/day · **Days 61–90:** 2×/day · **Days 91–120:** 1×/day *(shake well before use)* | **120 days** *(4 × 30-day blocks)* |
| 3 | **Nevanac eye drops** | Eye drop (NSAID suspension) | `1 drop 3 times a day for 15-20 days` | **Days 1–15:** 3×/day *(lower bound default; editable up to 20 days; shake well if instructed on bottle)* | **15 days** *(range 15–20d)* |
| 4 | **Trehalube E/D** | Eye drop (lubricant) | `1 drop 6 times a day for 6 months` / `[1 drop every 1 hour on the 1st & 2nd day]` | **Days 1–2:** hourly across 12h (13 doses/day). **Days 3–180:** 6×/day *(applied **last** in multi-drop sessions)* | **180 days** *(6 × 30-day blocks)* |
| 5 | **Cequa E/D** | Eye drop (cyclosporine) | `1 drop 2 times a day for 4-6 months` | **Days 1–120:** 2×/day *(lower bound default; editable up to 180 days / 6 months)* | **120 days** *(range 4–6 months)* |
| 6 | **Hifenac-P tablets** | Oral tablet | `1 tablet twice a day for 2-3 days` | **Days 1–2:** 2×/day after food *(lower bound default; editable to 3 days / 6 tablets)* | **4 tablets** *(range 4–6 tabs)* |
| 7 | **Limcee tablets** | Oral tablet (Vitamin C) | `1 tablet once a day for 15 days` | **Days 1–15:** 1×/day **after lunch** *(printed sheet does not specify a meal; default **13:30** per verbal advice)* | **15 tablets** |
| 8 | **BIODEE 60K Cap** | Oral capsule (Vitamin D3) | `1 tablet for 1 week for 4 weeks` *(printed typo — see Safety Note below)* | **Once a week for 4 weeks:** **Days 1, 8, 15, 22** (1 capsule per week with meal) | **4 capsules** |

---

## 2. Counting Conventions & Clinical Safety Notes

1. **Day 1 = Surgery Day:** Every user supplies their actual surgery date, which is counted as **Day 1**.
2. **30-Day Months:** Taper months use fixed 30-day blocks for clarity and predictability (`Month 1 = Days 1–30`, `Month 2 = Days 31–60`, `Month 3 = Days 61–90`, `Month 4 = Days 91–120`, `Month 6 = Days 1–180`).
3. **Lower-Bound Defaults (Cost-Conscious):** Ranged medications default to the lower bound printed on the sheet (`Vigamox` 15 days total including Day 1, `Nevanac` 15 days, `Cequa` 4 months / 120 days, `Hifenac-P` 2 days / 4 tablets). Users can adjust any duration in onboarding or **Settings** if their doctor extends a course.
4. **CRITICAL — `BIODEE 60K Cap` Weekly Dosing:** The printed sheet reads *"1 tablet for 1 week for 4 weeks"*, which is a wording error for **1 capsule once a week for 4 weeks** (4 capsules total). Cholecalciferol 60,000 IU is standard **weekly** dosing — **never daily**.
5. **Multi-Drop Application Order & 5-Minute Gap:** When multiple eye drops are due at the same time, put in thinner medicated drops first and save the thicker lubricating drop (`Trehalube`) for **last**, waiting **5 minutes between each drop** so earlier drops are not washed out:
   1. `Vigamox` (antibiotic) — `+0 min`
   2. `FLURISONE` (steroid suspension — *shake well*) — `+5 min`
   3. `Nevanac` (NSAID suspension — *shake well if instructed*) — `+10 min`
   4. `Cequa` (cyclosporine) — `+15 min`
   5. `Trehalube` (lubricant — **last**) — `+20 min`
6. **1 drop = per eye** (both operated eyes, unless instructed otherwise by the doctor).

---

## 3. Dynamic 12-Hour Scheduling Rule

- **Default daily window:** `09:00 – 21:00` (**12 hours** / 720 minutes, default timezone `Asia/Kolkata`).
- **Equal spacing (inclusive endpoints, rounded to nearest 5 minutes):**
  - Hourly: every 60 min across 12h (**13 doses**: `09:00, 10:00, …, 21:00`)
  - 6×/day: `09:00, 11:25, 13:50, 16:10, 18:35, 21:00` (~2h 24m apart)
  - 4×/day: `09:00, 13:00, 17:00, 21:00` (4h apart)
  - 3×/day: `09:00, 15:00, 21:00` (6h apart)
  - 2×/day: `09:00, 21:00` (12h apart)
  - 1×/day: `09:00` (morning)
- **Flexible wake-up shift:** If the user completes their first morning batch late (e.g., `10:30`), the bot asks for confirmation (`Shift today to 10:30–22:30` vs `Keep 9:00–21:00`). Next calendar day automatically resets to `09:00–21:00`.
- **Late wake-up (>12:00):** Keeps the exact 12-hour span (e.g., `14:00–02:00`) with a gentle note and a 1-tap **"Compress before midnight"** option.

---

## 4. What Should Be Expected After Treatment (Post-Op Guidance)

1. **Days 1–4:** Discomfort, foreign body sensation, watering, redness, and lid swelling are quite likely during the first 3–4 days.
2. **Days 1–6:** Take rest as much as possible for the first 5–6 days after surgery.
3. **Healing & Dryness:** The eye is adjusting and takes time to heal and settle. Dryness will last a couple of months; avoid comparing both eyes.
4. **Weeks 1–3 & Month 1:** In PRK, vision starts regaining in 1–3 weeks. **Most important:** never rub the operated eyes hard for 1 month after surgery.
5. **Diet & Sleep:** No restriction on diet. While sleeping, you may sleep on either side.
6. **Day 3+ Bath/Shower:** You may start taking a bath/shower from **Day 3 onwards** without letting water, soap, or shampoo into the eyes.
7. **Driving:** Start driving only when comfortable with vision, especially night driving *(printed sheet says "right driving")*.
8. **Day 365+ Annual Check-up:** Once-a-year routine complete eye check-up is important for life.
- **Eye Protection:** Use polarized / UV-protected goggles for eye protection.
## 5. Day 6 Update (Bandage Contact Lens Removal)

After bandage contact lens (BCL) removal around **Day 6**, the clinic updates the routine as follows *(product box photos intentionally omitted from this public repo)*:

| # | Medication | Composition | Regimen | Notes |
| :- | :--- | :--- | :--- | :--- |
| 5b | **Cizia® Eye Drops** *(replaces Cequa)* | Cyclosporine Ophthalmic Solution `0.09% w/v` (5 ml) | **2×/day** *(same continuous course)* | Room-temperature alternative (**no refrigeration needed**). Switch from `Cequa` once the Cequa bottle finishes (`Day 6+` toggle in Bot & Mini App). |
| 9 | **Ducira® Gel** *(new addition)* | Hydroxypropyl Methylcellulose (Hypromellose) Ophthalmic Gel `0.3% w/w` (10 g) | **2×/day — Morning & Night (`M–N`)** from **Day 6** | Pull lower eyelid gently and apply **like kajal**, **strictly LAST after `Trehalube`** (5-min gap + 3-min eyes-closed rest). Continue until tube finishes (default 60-day roadmap). |
| 3b | **Nevanac eye drops** *(finish existing bottle)* | NSAID suspension | **3×/day** until bottle ends | No new refill issued at BCL removal. Active at 3×/day until the user taps **`Nevanac finished`** (`Day 6+` button in Bot & Mini App; 30-day safety cap). |

> **Refilled on Day 6:** Fresh bottles of `Vigamox`, `FLURISONE`, and `Trehalube` continue unchanged on the same schedule.

