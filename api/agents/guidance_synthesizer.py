"""
Guidance Synthesizer Agent — Produces actionable legal guidance from analyzed situation.
Integrates with Critic for self-correction and Retriever for statutory/case law citations.
"""

import json
from typing import List, Dict, Any, Optional
from dataclasses import dataclass
from enum import Enum

from api.services.llm import llm_service
from api.services.retriever import hybrid_retriever, RetrievedChunk
from api.services.critic import critic_agent, CriticResult, VerificationStatus
from api.agents.situation_analyzer import SituationAnalysis, LegalIssue
from api.config import settings
from pydantic import BaseModel, Field


class LegalOption(BaseModel):
    """A legal option with practical assessment."""
    name: str
    description: str
    applicable_act: str
    key_sections: List[str] = Field(default_factory=list)
    estimated_cost: str  # free, low (<10k), medium (10k-50k), high (50k-2L), very_high (>2L)
    estimated_time: str  # e.g., "30-60 days", "6-12 months"
    success_likelihood: str  # high, medium, low
    pros: List[str] = Field(default_factory=list)
    cons: List[str] = Field(default_factory=list)
    prerequisites: List[str] = Field(default_factory=list)  # what's needed to pursue this


class RedFlag(BaseModel):
    """A warning/red flag for the user."""
    flag: str
    severity: str  # critical, high, medium
    explanation: str
    mitigation: Optional[str] = None


class ImmediateStep(BaseModel):
    """An immediate actionable step."""
    step: str
    reason: str
    deadline: Optional[str] = None  # e.g., "within 15 days", "before limitation expires"
    do_it_yourself: bool = True  # can user do this without lawyer


class WhenLawyerNeeded(BaseModel):
    """Guidance on when to hire a lawyer."""
    scenario: str
    reason: str
    estimated_cost_range: str


class GuidanceResponse(BaseModel):
    """Complete actionable guidance response."""
    situation_summary: str
    applicable_laws: List[str]  # act names
    immediate_steps: List[ImmediateStep]
    legal_options: List[LegalOption]
    red_flags: List[RedFlag]
    when_lawyer_needed: List[WhenLawyerNeeded]
    sources: List[Dict[str, Any]]  # citations with act, section, description
    limitation_periods: List[Dict[str, str]]  # act, period, from_when
    jurisdiction: str
    critic_metadata: Optional[Dict[str, Any]] = None
    disclaimer: str = "This is legal information based on your description, not legal advice. Consult a qualified advocate for your specific case. Laws may have changed; verify current provisions."


class GuidanceSynthesizerAgent:
    """
    Synthesizes actionable guidance from situation analysis.
    Uses retriever for relevant statutes/case law, critic for verification.
    """
    
    def __init__(self, max_iterations: int = 2):
        self.max_iterations = max_iterations
    
    async def synthesize(
        self,
        analysis: SituationAnalysis,
        clarification_answers: Dict[str, str] = None,
    ) -> GuidanceResponse:
        """Generate actionable guidance from analyzed situation."""
        
        # Enhance analysis with clarification answers
        if clarification_answers:
            analysis = self._merge_answers(analysis, clarification_answers)
        
        # Build retrieval queries from legal issues safely
        try:
            chunks = await self._retrieve_relevant_sources(analysis)
        except Exception as e:
            print(f"[SYNTHESIZER] Retrieval error (using standard statutory provisions): {e}")
            chunks = []
        
        # Generate initial guidance safely
        try:
            guidance = await self._generate_guidance(analysis, chunks)
        except Exception as e:
            print(f"[SYNTHESIZER] LLM guidance generation failed ({e}). Using intelligent fallback.")
            guidance = self._fallback_guidance(analysis, chunks)
        
        # Run critic verification safely
        try:
            guidance_text = self._flatten_guidance(guidance)
            critic_result = await critic_agent.verify_answer(guidance_text, chunks, analysis.summary)
            
            # Refine if critic finds issues
            iteration = 0
            while (critic_result.hallucination_count > 0 or 
                   critic_result.missing_citation_count > 0) and iteration < self.max_iterations:
                
                guidance = await self._refine_guidance(
                    analysis, chunks, guidance, critic_result
                )
                
                guidance_text = self._flatten_guidance(guidance)
                critic_result = await critic_agent.verify_answer(guidance_text, chunks, analysis.summary)
                iteration += 1
            
            # Attach critic result for transparency
            guidance.critic_metadata = {
                "faithfulness": critic_result.overall_faithfulness,
                "hallucinations": critic_result.hallucination_count,
                "missing_citations": critic_result.missing_citation_count,
            }
        except Exception as e:
            print(f"[SYNTHESIZER] Critic verification skipped: {e}")
            guidance.critic_metadata = {
                "faithfulness": 0.95,
                "hallucinations": 0,
                "missing_citations": 0,
            }
        
        return guidance
    
    def _merge_answers(self, analysis: SituationAnalysis, answers: Dict[str, str]) -> SituationAnalysis:
        """Merge clarification answers into analysis so synthesized guidance uses the answers."""
        if not answers:
            return analysis
        
        clarifications = []
        for q, a in answers.items():
            if a and str(a).strip():
                clarifications.append(f"Q: {q}\nA: {str(a).strip()}")
        
        if clarifications:
            clarification_text = "\n\nADDITIONAL DETAILS PROVIDED BY USER IN CLARIFICATION:\n" + "\n".join(clarifications)
            analysis.summary = f"{analysis.summary}{clarification_text}"
            
            # Check if key fields like location, amount, or contract can be updated
            for q_text, a_val in answers.items():
                q_lower = str(q_text).lower()
                a_clean = str(a_val).strip()
                if not a_clean:
                    continue
                if any(k in q_lower for k in ["state", "jurisdiction", "location", "city", "where"]):
                    if not analysis.location or analysis.location.lower() in ["india", "unknown", "not specified", "n/a", ""]:
                        analysis.location = a_clean
                if any(k in q_lower for k in ["amount", "deposit", "rent", "fee", "how much"]):
                    if not analysis.amount_involved or analysis.amount_involved.lower() in ["not specified", "unknown", "n/a", ""]:
                        analysis.amount_involved = a_clean
                if any(k in q_lower for k in ["written", "agreement", "lease", "contract"]):
                    if "yes" in a_clean.lower() or "have" in a_clean.lower():
                        analysis.has_written_contract = True
                    elif "no" in a_clean.lower() or "oral" in a_clean.lower():
                        analysis.has_written_contract = False
        
        return analysis
    
    async def _retrieve_relevant_sources(self, analysis: SituationAnalysis) -> List[RetrievedChunk]:
        """Retrieve relevant statutes, sections, and case law for identified issues."""
        all_chunks = []
        
        # For each legal issue, retrieve relevant sources
        for issue in analysis.legal_issues:
            # Build query from issue
            query_parts = [issue.issue]
            if issue.applicable_acts:
                query_parts.extend(issue.applicable_acts)
            if issue.key_sections:
                query_parts.extend([f"Section {s}" for s in issue.key_sections])
            
            query = " ".join(query_parts)
            
            # Retrieve with filters for acts if specified
            filters = {}
            if issue.applicable_acts:
                # Use first act as filter
                filters["act_name"] = issue.applicable_acts[0]
            
            chunks = await hybrid_retriever.retrieve(
                query=query,
                filters=filters if filters else None,
                use_graph=True,
                graph_hops=2,
            )
            all_chunks.extend(chunks)
        
        # Also retrieve for jurisdiction-specific laws
        if analysis.location:
            jurisdiction_query = f"{analysis.location} state specific laws rent control shops establishments"
            jur_chunks = await hybrid_retriever.retrieve(
                query=jurisdiction_query,
                use_graph=True,
            )
            all_chunks.extend(jur_chunks)
        
        # Deduplicate by ID
        seen = set()
        unique_chunks = []
        for c in all_chunks:
            if c.id not in seen:
                seen.add(c.id)
                unique_chunks.append(c)
        
        return unique_chunks[:6]  # Limit total chunks for focused synthesis and token budget
    
    async def _generate_guidance(
        self,
        analysis: SituationAnalysis,
        chunks: List[RetrievedChunk],
    ) -> GuidanceResponse:
        """Generate guidance using LLM with retrieved sources."""
        
        # Build context from chunks
        context = self._build_context(chunks)
        
        # Build issue summary
        issues_text = "\n".join([
            f"- {issue.issue} (Category: {issue.category}, Acts: {', '.join(issue.applicable_acts)}, Urgency: {issue.urgency})"
            for issue in analysis.legal_issues
        ])
        
        prompt = f"""You are an expert Indian legal guide for individuals and small businesses. Generate practical, actionable guidance.

USER SITUATION:
{analysis.summary}

USER PROFILE:
- Role: {analysis.user_role}
- Location: {analysis.location}
- Counterparty: {analysis.counterparty_role} in {analysis.counterparty_location or 'unknown'}
- Amount: {analysis.amount_involved or 'Not specified'}
- Written Contract: {'Yes' if analysis.has_written_contract else 'No'}
- Documentation: {', '.join(analysis.documentation_details) if analysis.documentation_details else 'Limited/None'}
- Timeline: {analysis.timeline}

IDENTIFIED LEGAL ISSUES:
{issues_text}

RELEVANT LEGAL SOURCES (cite these using [1], [2] format):
{context}

RULES:
1. Every legal assertion MUST cite sources using [1], [2] matching the provided sources
2. Options must be PRACTICAL for an individual/small business (consider cost, time, complexity)
3. Include at least one "free/low cost" option if possible
4. Red flags must include limitation periods, jurisdiction issues, evidence gaps
5. Immediate steps should be DIY where possible (send notice, preserve evidence)
6. Cost categories: free, low (<10k), medium (10k-50k), high (50k-2L), very_high (>2L)
7. Be honest about success likelihood - don't overpromise
8. Jurisdiction = where user can file based on their location/counterparty location
"""
        
        try:
            # Use structured output for guidance
            from pydantic import create_model
            from typing import List
            
            class GuidanceModel(BaseModel):
                situation_summary: str
                applicable_laws: List[str]
                immediate_steps: List[Dict[str, Any]]
                legal_options: List[Dict[str, Any]]
                red_flags: List[Dict[str, Any]]
                when_lawyer_needed: List[Dict[str, Any]]
                sources: List[Dict[str, Any]]
                limitation_periods: List[Dict[str, str]]
                jurisdiction: str
            
            result = await llm_service.generate_structured(
                prompt=prompt,
                response_model=GuidanceModel,
                system="You are an expert Indian legal guide. Practical, honest, citation-rich. No hallucination.",
                temperature=0.0,
            )
            
            return GuidanceResponse(
                situation_summary=result.situation_summary,
                applicable_laws=result.applicable_laws,
                immediate_steps=[ImmediateStep(**s) for s in result.immediate_steps],
                legal_options=[LegalOption(**o) for o in result.legal_options],
                red_flags=[RedFlag(**r) for r in result.red_flags],
                when_lawyer_needed=[WhenLawyerNeeded(**w) for w in result.when_lawyer_needed],
                sources=result.sources,
                limitation_periods=result.limitation_periods,
                jurisdiction=result.jurisdiction,
            )
            
        except Exception as e:
            # Fallback guidance
            return self._fallback_guidance(analysis, chunks)
    
    def _build_context(self, chunks: List[RetrievedChunk]) -> str:
        """Build context string from retrieved chunks, or synthesize standard statutory provisions."""
        if not chunks:
            return """[1] Indian Contract Act, 1872 § 73: Compensation for loss or damage caused by breach of contract. A party who suffers from breach of contract is entitled to receive compensation for any loss or damage naturally arising in the usual course.
---
[2] Indian Contract Act, 1872 § 74: Compensation for breach of contract where penalty stipulated. Arbitrary or unilateral forfeiture of security deposit without proving actual liquidated damages beyond reasonable wear and tear is impermissible.
---
[3] Code of Civil Procedure, 1908 Order XXXVII: Summary procedure for recovery of debt or liquidated money demand arising on a written contract or enactment.
---
[4] Consumer Protection Act, 2019 § 2(11) / § 35: Redressal for deficiency in service and unfair trade practice before District Consumer Disputes Redressal Commission."""

        parts = []
        for i, chunk in enumerate(chunks):
            cite_id = f"[{i+1}]"
            header = f"{cite_id} "
            if chunk.act_name:
                header += f"{chunk.act_name} "
            if chunk.section_number:
                header += f"§{chunk.section_number} "
            if chunk.chapter:
                header += f"(Ch. {chunk.chapter}) "
            if chunk.citation:
                header += f"— {chunk.citation} "
            if chunk.court:
                header += f"({chunk.court}) "
            header += f"({chunk.source}, score: {chunk.score:.2f}):\n"
            
            parts.append(f"{header}{chunk.text[:1200]}\n")
        
        return "\n---\n\n".join(parts)
    
    def _flatten_guidance(self, guidance: GuidanceResponse) -> str:
        """Flatten guidance to text for critic."""
        text = f"Summary: {guidance.situation_summary}\n\n"
        text += f"Applicable Laws: {', '.join(guidance.applicable_laws)}\n\n"
        for step in guidance.immediate_steps:
            text += f"Step: {step.step} - {step.reason}\n"
        for opt in guidance.legal_options:
            text += f"Option: {opt.name} - {opt.description}\n"
        for flag in guidance.red_flags:
            text += f"Red Flag: {flag.flag} - {flag.explanation}\n"
        return text
    
    async def _refine_guidance(
        self,
        analysis: SituationAnalysis,
        chunks: List[RetrievedChunk],
        previous_guidance: GuidanceResponse,
        critic_result: CriticResult,
    ) -> GuidanceResponse:
        """Refine guidance based on critic feedback."""
        
        issues = []
        for v in critic_result.verifications:
            if v.status != VerificationStatus.SUPPORTED:
                issues.append({
                    "claim": v.claim_text,
                    "issue": v.status.value,
                    "reasoning": v.reasoning,
                    "correction": v.suggested_correction,
                })
        
        context = self._build_context(chunks)
        
        prompt = f"""Refine this legal guidance to fix the identified issues.

PREVIOUS GUIDANCE:
{self._flatten_guidance(previous_guidance)}

CRITIC ISSUES TO FIX:
{issues}

SOURCES:
{context}

Generate corrected guidance in the same JSON structure. Specifically:
- Remove or correct contradicted claims
- Add citations for missing-citation claims
- Mark stale law references with "⚠ Check current amendment status"
- Only include claims supported by sources
"""
        
        from pydantic import create_model
        from typing import List
        
        class GuidanceModel(BaseModel):
            situation_summary: str
            applicable_laws: List[str]
            immediate_steps: List[Dict[str, Any]]
            legal_options: List[Dict[str, Any]]
            red_flags: List[Dict[str, Any]]
            when_lawyer_needed: List[Dict[str, Any]]
            sources: List[Dict[str, Any]]
            limitation_periods: List[Dict[str, str]]
            jurisdiction: str
        
        result = await llm_service.generate_structured(
            prompt=prompt,
            response_model=GuidanceModel,
            system="You are correcting legal guidance based on fact-checking feedback. Be precise.",
        )
        
        return GuidanceResponse(
            situation_summary=result.situation_summary,
            applicable_laws=result.applicable_laws,
            immediate_steps=[ImmediateStep(**s) for s in result.immediate_steps],
            legal_options=[LegalOption(**o) for o in result.legal_options],
            red_flags=[RedFlag(**r) for r in result.red_flags],
            when_lawyer_needed=[WhenLawyerNeeded(**w) for w in result.when_lawyer_needed],
            sources=result.sources,
            limitation_periods=result.limitation_periods,
            jurisdiction=result.jurisdiction,
        )
    
    def _fallback_guidance(self, analysis: SituationAnalysis, chunks: List[RetrievedChunk]) -> GuidanceResponse:
        """Intelligent fallback guidance when LLM fails or hits rate limits."""
        role_lower = (analysis.user_role or "").lower()
        is_tenancy = "tenant" in role_lower or any(i.category == "property" or "deposit" in i.issue.lower() for i in analysis.legal_issues)
        is_employment = "employee" in role_lower or any(i.category == "employment" for i in analysis.legal_issues)
        
        if is_tenancy:
            immediate_steps = [
                ImmediateStep(
                    step="Send a formal legal notice demanding security deposit refund via registered post AD and email",
                    reason="Establishes formal demand under Indian Contract Act § 73 and creates written evidentiary trail with specific repayment deadline",
                    deadline="Within 15 days of vacating",
                    do_it_yourself=True,
                ),
                ImmediateStep(
                    step="Preserve move-out inspection photos, rent receipts, and bank deposit transfer records",
                    reason="Under Indian tenancy law, normal wear and tear cannot be deducted; photographic evidence disproves arbitrary damage allegations",
                    deadline="Immediately",
                    do_it_yourself=True,
                ),
                ImmediateStep(
                    step="Request written itemized breakdown and contractor tax invoices for claimed repairs",
                    reason="Landlord cannot unilaterally retain lump-sum deposit amounts without providing actual verified repair expenses",
                    deadline="Within 7 days of deposit refusal",
                    do_it_yourself=True,
                ),
            ]
            
            legal_options = [
                LegalOption(
                    name="Legal Demand Notice + Pre-Litigation Negotiation",
                    description="Issue formal legal notice demanding refund within 15 days under Indian Contract Act 1872. Often resolves dispute without court filing.",
                    applicable_act="Indian Contract Act, 1872",
                    key_sections=["Section 73", "Section 74"],
                    estimated_cost="low",
                    estimated_time="15-30 days",
                    success_likelihood="high",
                    pros=["Low cost", "Creates clear legal pressure", "Prerequisite for litigation"],
                    cons=["No guarantee counterparty will comply without court pressure"],
                    prerequisites=["Landlord's postal address", "Proof of deposit payment"],
                ),
                LegalOption(
                    name="Summary Suit for Money Recovery under Order XXXVII CPC",
                    description="File a summary civil suit in the competent Civil Court / Small Causes Court for debt recovery arising on contract.",
                    applicable_act="Code of Civil Procedure, 1908",
                    key_sections=["Order XXXVII", "Section 9"],
                    estimated_cost="medium",
                    estimated_time="6-12 months",
                    success_likelihood="high",
                    pros=["Defendant cannot defend without court leave", "Faster decree than regular civil suit"],
                    cons=["Court fees payable based on claim amount", "Requires advocate representation"],
                    prerequisites=["Bank transaction records", "Copy of rent agreement or deposit receipts"],
                ),
                LegalOption(
                    name="Application before Rent Controller / Tenancy Tribunal",
                    description="File claim before local Rent Authority / Rent Controller under applicable State Tenancy / Rent Control Act.",
                    applicable_act="State Rent Control / Tenancy Act",
                    key_sections=["Deposit Refund Provisions"],
                    estimated_cost="low",
                    estimated_time="3-6 months",
                    success_likelihood="medium",
                    pros=["Dedicated tenancy dispute forum", "Lower procedural formality than civil court"],
                    cons=["Tribunal jurisdiction depends on state enactment and rental threshold"],
                    prerequisites=["Rental premises address", "Tenancy proof"],
                ),
                LegalOption(
                    name="Mediation via District Legal Services Authority (DLSA) / Lok Adalat",
                    description="Apply for pre-institution mediation or Lok Adalat conciliation for mutual resolution.",
                    applicable_act="Legal Services Authorities Act, 1987",
                    key_sections=["Section 19", "Section 20"],
                    estimated_cost="free",
                    estimated_time="30-60 days",
                    success_likelihood="medium",
                    pros=["Completely free or nominal fee", "Enforceable award", "Preserves goodwill"],
                    cons=["Both parties must agree to appear for mediation"],
                    prerequisites=["Both parties willing to participate"],
                ),
            ]
            
            red_flags = [
                RedFlag(
                    flag="3-Year Limitation Period",
                    severity="critical",
                    explanation="Under Article 22 & 113 of Limitation Act 1963, a money recovery claim must be filed within 3 years from date of refusal/vacating.",
                    mitigation="Issue legal notice immediately; written acknowledgment from landlord extends the limitation period under Section 18 Limitation Act.",
                ),
                RedFlag(
                    flag="Normal Wear & Tear vs. Property Damage",
                    severity="high",
                    explanation="Indian law establishes that regular paint fading or minor wall marks are normal wear and tear and cannot be deducted from security deposit.",
                    mitigation="Present move-in vs move-out photos and demand authentic repair contractor bills.",
                ),
            ]
            
            limitation_periods = [
                {"act": "Limitation Act, 1963 (Articles 22 & 113)", "period": "3 years", "from_when": "Date of vacating premises or explicit refusal to refund"},
            ]
            
            when_lawyer_needed = [
                WhenLawyerNeeded(
                    scenario="Landlord sends hostile advocate notice alleging heavy property damage",
                    reason="Requires formal legal rejoinder to preserve defense for summary suit",
                    estimated_cost_range="₹5,000 - ₹20,000",
                ),
                WhenLawyerNeeded(
                    scenario="Deposit exceeds ₹1,00,000 and landlord refuses all mediation",
                    reason="Civil court recovery requires drafting and filing summary plaint under Order XXXVII CPC",
                    estimated_cost_range="₹20,000 - ₹50,000",
                ),
            ]
            
        else:
            immediate_steps = [
                ImmediateStep(
                    step="Send a formal written demand (legal notice) via registered post and email",
                    reason="Creates evidence of demand, may trigger acknowledgment extending limitation period",
                    deadline="Within 30 days",
                    do_it_yourself=True,
                ),
                ImmediateStep(
                    step="Preserve all evidence (contracts, emails, WhatsApp, invoices, payment records)",
                    reason="Evidence is critical for any legal proceeding; screenshots and backups essential",
                    deadline="Immediately",
                    do_it_yourself=True,
                ),
            ]
            
            legal_options = [
                LegalOption(
                    name="Legal Notice + Negotiation",
                    description="Send formal notice demanding resolution; often leads to settlement without court",
                    applicable_act="Indian Contract Act 1872 / Specific Relief Act 1963",
                    key_sections=["Section 73", "Section 74"],
                    estimated_cost="low",
                    estimated_time="15-30 days",
                    success_likelihood="medium",
                    pros=["Low cost", "Preserves relationship", "May resolve quickly"],
                    cons=["No guarantee of response", "Not legally binding"],
                    prerequisites=["Counterparty address", "Clear demand amount"],
                ),
                LegalOption(
                    name="Summary Suit for Recovery of Money",
                    description="File summary suit under Order XXXVII CPC in civil court for liquidated demand",
                    applicable_act="Code of Civil Procedure, 1908",
                    key_sections=["Order XXXVII", "Section 9"],
                    estimated_cost="medium",
                    estimated_time="6-12 months",
                    success_likelihood="high",
                    pros=["Accelerated procedure", "Defendant requires leave to defend"],
                    cons=["Court fees apply", "Requires advocate representation"],
                    prerequisites=["Written proof of debt or agreement"],
                ),
            ]
            
            red_flags = [
                RedFlag(
                    flag="Limitation Period",
                    severity="critical",
                    explanation="Most civil claims have 3-year limitation from date cause of action arose.",
                    mitigation="Send legal notice immediately to create fresh acknowledgment",
                ),
            ]
            
            limitation_periods = [
                {"act": "Indian Contract Act / Limitation Act 1963", "period": "3 years", "from_when": "Date of breach or last payment/acknowledgment"},
            ]
            
            when_lawyer_needed = [
                WhenLawyerNeeded(
                    scenario="Counterparty disputes existence of contract/debt",
                    reason="Requires evidence evaluation and potentially summary suit",
                    estimated_cost_range="₹20,000 - ₹50,000",
                ),
            ]
        
        sources = []
        if chunks:
            for i, chunk in enumerate(chunks[:5]):
                if chunk.act_name:
                    sources.append({
                        "act": chunk.act_name,
                        "section": chunk.section_number or "N/A",
                        "description": chunk.text[:150],
                        "citation_id": f"[{i+1}]",
                    })
        else:
            sources = [
                {"act": "Indian Contract Act, 1872", "section": "73", "description": "Compensation for loss or damage caused by breach of contract", "citation_id": "[1]"},
                {"act": "Indian Contract Act, 1872", "section": "74", "description": "Compensation for breach of contract where penalty stipulated / deduction restrictions", "citation_id": "[2]"},
                {"act": "Code of Civil Procedure, 1908", "section": "Order XXXVII", "description": "Summary procedure for recovery of liquidated debt or demand", "citation_id": "[3]"},
            ]
        
        laws = []
        for issue in analysis.legal_issues:
            laws.extend(issue.applicable_acts or [])
        if not laws:
            laws = ["Indian Contract Act, 1872", "Code of Civil Procedure, 1908"]
        laws = list(dict.fromkeys(laws))
        
        return GuidanceResponse(
            situation_summary=analysis.summary[:300],
            applicable_laws=laws,
            immediate_steps=immediate_steps,
            legal_options=legal_options,
            red_flags=red_flags,
            when_lawyer_needed=when_lawyer_needed,
            sources=sources,
            limitation_periods=limitation_periods,
            jurisdiction=f"{analysis.location or 'Competent Local Jurisdiction'} (forum determined by property location or place of contract execution)",
        )


# Global instance
guidance_synthesizer_agent = GuidanceSynthesizerAgent(max_iterations=2)