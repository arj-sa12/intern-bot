"""The agents of the pipeline, in the order they run:

scout      finds recent papers on your topics, picks the group leader (PI), applies location,
           seniority and draftbin filters (no LLM)
screener   LLM: is this group a realistic fit for you, at your level? picks the hook and your angle
contact    finds the PI's email and homepage (paper PDF, ORCID, affiliations, web search; no LLM)
profiler   LLM: short brief on the PI (title, current focus, openings, how to address them)
writer     LLM: drafts the personalised email from about_me.txt + paper + brief
editor     LLM + rule checks: fact-checks against the abstract and your profile, removes AI-style
           writing, flattery and weak points
mailer     saves the approved email into your IITD webmail Drafts folder (IMAP)
"""
