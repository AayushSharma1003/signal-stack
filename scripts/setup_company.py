"""Terminal flow for steps 1-4 (the Streamlit UI will call the same functions).

  python -m scripts.setup_company --name "MeetUniversity" --url https://www.meetuniversity.com
  python -m scripts.setup_company --name "MeetUniversity" --url https://www.meetuniversity.com --skip-research
"""
import argparse

from signalstack import interview
from signalstack.db import Company, get_session, init_db
from signalstack.profile import profile_text
from signalstack.research import research_company


def get_or_create(name: str, url: str) -> int:
    with get_session() as s:
        c = s.query(Company).filter(Company.name == name).first()
        if not c:
            c = Company(name=name, url=url)
            s.add(c)
            s.flush()
        return c.id


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--skip-research", action="store_true")
    ap.add_argument("--no-interview", action="store_true")
    args = ap.parse_args()

    init_db()
    cid = get_or_create(args.name, args.url)
    if not args.skip_research:
        research = research_company(cid)
        print("\nKNOWLEDGE GAPS:")
        for g in research.get("knowledge_gaps", []):
            print(f"  - {g.get('topic')}: {g.get('why_it_matters')}")
    print("\n" + "=" * 70 + "\nINITIAL PROFILE\n" + "=" * 70)
    print(profile_text(cid, with_ids=True))

    if args.no_interview:
        return
    print("\n" + "=" * 70 + "\nFOUNDER INTERVIEW  (type 'skip' to skip a confidential question, 'quit' to pause)\n" + "=" * 70)
    while True:
        turn = interview.next_question(cid)
        if turn is None:
            break
        st = interview.state(cid)
        label = "Follow-up" if turn.is_followup else f"Q{st['main_done'] + 1}/{interview.MAIN_QUESTIONS}"
        print(f"\n{label} [{turn.topic}]  {turn.question}\n   (why: {turn.rationale})")
        ans = input("> ").strip()
        if ans.lower() == "quit":
            print("Paused. Run again with --skip-research to continue.")
            return
        if ans.lower() == "skip" or not ans:
            interview.skip(turn.id)
        else:
            n = interview.answer(turn.id, ans)
            print(f"   profile updated with {n} item(s)")
    print("\n" + "=" * 70 + "\nFINAL PROFILE\n" + "=" * 70)
    print(profile_text(cid, with_ids=True))


if __name__ == "__main__":
    main()
