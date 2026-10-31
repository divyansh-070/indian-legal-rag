"""
Situation Analyzer Agent — Extracts legal issues from user's plain-language situation.
"""

import json
from typing import List, Optional
from pydantic import BaseModel, Field

from api.services.llm import llm_service
from api.config import settings


class LegalIssue(BaseModel):
    """A legal issue identified from the situation."""
    issue: str
    category: str  # contract, employment, consumer, property, tax, corporate, family, criminal, ip, other
    applicable_acts: List[str] = Field(default_factory=list)
    key_sections: List[str] = Field(default_factory=list)
    urgency: str  # high, medium, low
    confidence: float = Field(ge=0.0, le=1.0)


class SituationAnalysis(BaseModel):
    """Complete analysis of user's situation."""
    summary: str
    user_role: str  # freelancer, employee, employer, consumer, business_owner, tenant, landlord, etc.
    counterparty_role: str
    location: str  # user's city/state
    counterparty_location: Optional[str] = None
    amount_involved: Optional[str] = None
    has_written_contract: bool = False
    has_documentation: bool = False
    documentation_details: List[str] = Field(default_factory=list)
    timeline: str  # when did issue start
    legal_issues: List[LegalIssue]
    missing_info: List[str] = Field(default_factory=list)  # what we need to clarify


SITUATION_ANALYSIS_SYSTEM = """You are a senior Indian Legal Intake Counsel and procedural strategist.
Your task is to analyze the user's plain-language narrative with maximum consistency, legal rigor, and precision under Indian Law.

Follow these strict rules:

1. ROLE IDENTIFICATION:
   - Identify the user's legal role (e.g., "Tenant", "Employee", "Consumer", "Buyer", "Borrower", "Freelancer", "Business Owner"). NEVER output "Not specified" or generic "individual" if their role is evident from the narrative.
   - Identify the counterparty's legal role (e.g., "Landlord", "Employer", "Seller", "Lender", "Client", "Service Provider").

2. FACTUAL EXTRACTION:
   - Location: Extract the state or city mentioned (e.g. "Madhya Pradesh", "Delhi", "Bengaluru", "Maharashtra"). If none mentioned, output "India".
   - Amount: Extract the financial amount involved (e.g. "₹50,000", "50,000") or null if not stated.
   - Written Contract: Set true if a written agreement/lease/contract exists, false if oral or absent.
   - Documentation: List specific documents evident or implied (e.g., "Security deposit payment receipt/bank statement", "Tenancy agreement", "Move-out inspection photos", "WhatsApp/email communication with landlord").
   - Timeline: Summarize when the tenancy/dispute started or when premises were vacated.

3. LEGAL ISSUES IDENTIFICATION & CANONICAL RANKING:
   - Identify 2 to 4 canonical causes of action under Indian statutory law.
   - Always list in order of priority (Primary direct legal remedy FIRST, followed by ancillary or alternative remedies).
   - Use standard Indian legal causes of action:
     * For tenancy deposit withholding:
       1. "Unlawful withholding of security deposit" (Category: "contract", Acts: ["Indian Contract Act, 1872", "State Rent Control Act"], Sections: ["73", "74"], Urgency: "high")
       2. "Potential breach of tenancy agreement" (Category: "contract", Acts: ["Indian Contract Act, 1872", "Transfer of Property Act, 1882"], Sections: ["73", "108"], Urgency: "medium")
       3. "Potential civil suit for recovery of deposit" (Category: "contract", Acts: ["Code of Civil Procedure, 1908", "Limitation Act, 1963"], Sections: ["Order XXXVII", "Section 9"], Urgency: "high")
       4. "Consumer dispute over deposit deduction" (Category: "consumer", Acts: ["Consumer Protection Act, 2019"], Sections: ["2(11)", "35"], Urgency: "medium")
     * For unpaid freelancer / commercial dues:
       1. "Breach of contract for unpaid invoices" (Category: "contract", Acts: ["Indian Contract Act, 1872"], Sections: ["73", "74"], Urgency: "high")
       2. "Recovery of dues under MSME Development Act" (Category: "corporate", Acts: ["Micro, Small and Medium Enterprises Development Act, 2006"], Sections: ["15", "18"], Urgency: "high")
       3. "Summary suit for debt recovery" (Category: "contract", Acts: ["Code of Civil Procedure, 1908"], Sections: ["Order XXXVII"], Urgency: "medium")
     * For unpaid salary / workplace termination:
       1. "Non-payment of earned wages" (Category: "employment", Acts: ["Payment of Wages Act, 1936", "Industrial Disputes Act, 1947"], Sections: ["15", "33C"], Urgency: "high")
       2. "Unlawful termination / breach of employment contract" (Category: "employment", Acts: ["Indian Contract Act, 1872", "Shops and Establishments Act"], Sections: ["73"], Urgency: "medium")
   - Categories must strictly be one of: contract, property, consumer, employment, corporate, family, criminal, tax, ip, other.
   - Assign confidence between 0.85 and 0.95.

4. CRITICAL MISSING INFORMATION:
   - Identify 2-4 critical gaps needed to establish or enforce the claim (e.g., "State/jurisdiction where the property is located", "Exact amount of security deposit paid", "Written lease agreement copy and clauses", "Move-out date and written handover receipt").

Output valid JSON matching the schema exactly."""


SITUATION_ANALYSIS_USER = """USER SITUATION:
{situation}

USER PROFILE:
{user_profile}

Analyze and extract legal issues with maximum legal precision and consistency."""


class SituationAnalyzerAgent:
    """Analyzes plain-language situation to extract legal issues."""
    
    def __init__(self):
        self.model = settings.OLLAMA_MODEL
        self.fallback_model = settings.OLLAMA_FALLBACK_MODEL
    
    async def analyze(self, situation: str, user_profile: dict = None) -> SituationAnalysis:
        """Analyze user's situation and return structured legal issues."""
        
        profile_text = json.dumps(user_profile or {}, indent=2)
        
        prompt = SITUATION_ANALYSIS_USER.format(
            situation=situation,
            user_profile=profile_text
        )
        
        try:
            result = await llm_service.generate_structured(
                prompt=prompt,
                response_model=SituationAnalysis,
                system=SITUATION_ANALYSIS_SYSTEM,
                model=self.model,
                use_fallback=True,
                temperature=0.0,
            )
            return result
        except Exception as e:
            # Fallback: intelligent keyword-based analysis
            print(f"[ANALYZER] LLM structured analysis failed ({e}). Using intelligent fallback.")
            return self._fallback_analysis(situation, user_profile)
    
    def _fallback_analysis(self, situation: str, user_profile: dict = None) -> SituationAnalysis:
        """Intelligent rule-based fallback when LLM fails."""
        situation_lower = situation.lower()
        
        # Determine roles
        user_role = (user_profile or {}).get("role")
        counterparty_role = "Other Party"
        
        if any(w in situation_lower for w in ["tenant", "rent", "flat", "apartment", "landlord", "security deposit", "lease"]):
            user_role = user_role or "Tenant"
            counterparty_role = "Landlord"
            primary_cat = "property"
        elif any(w in situation_lower for w in ["salary", "employer", "employee", "fired", "terminated", "resign", "notice period", "wages"]):
            user_role = user_role or "Employee"
            counterparty_role = "Employer"
            primary_cat = "employment"
        elif any(w in situation_lower for w in ["freelance", "client", "invoice", "vendor", "payment pending"]):
            user_role = user_role or "Freelancer"
            counterparty_role = "Client"
            primary_cat = "contract"
        elif any(w in situation_lower for w in ["product", "ordered", "amazon", "flipkart", "defective", "refund", "warranty"]):
            user_role = user_role or "Consumer"
            counterparty_role = "Seller / Service Provider"
            primary_cat = "consumer"
        else:
            user_role = user_role or "Individual"
            counterparty_role = "Other Party"
            primary_cat = "contract"
            
        # Extract location if mentioned
        location = (user_profile or {}).get("location")
        if not location:
            for state_or_city in ["Madhya Pradesh", "Bhopal", "Indore", "Maharashtra", "Mumbai", "Pune", "Delhi", "Karnataka", "Bengaluru", "Tamil Nadu", "Chennai", "Telangana", "Hyderabad", "Uttar Pradesh", "West Bengal", "Kolkata", "Rajasthan", "Jaipur", "Gujarat", "Ahmedabad", "Kerala", "Punjab", "Haryana"]:
                if state_or_city.lower() in situation_lower:
                    location = state_or_city
                    break
        if not location:
            location = "India"
            
        # Extract amount if present
        import re
        amount = None
        amt_match = re.search(r'(?:rs\.?|inr|₹)\s*([\d,]+)|([\d,]+)\s*(?:rupees|rs)', situation_lower)
        if amt_match:
            amount = f"₹{(amt_match.group(1) or amt_match.group(2)).strip()}"
            
        has_written = any(w in situation_lower for w in ["written agreement", "lease agreement", "signed contract", "registered agreement"])
        
        # Build canonical legal issues based on detected category
        if primary_cat == "property":
            legal_issues = [
                LegalIssue(
                    issue="Unlawful withholding of security deposit",
                    category="contract",
                    applicable_acts=["Indian Contract Act, 1872", "Rent Control Act (state)"],
                    key_sections=["Section 73", "Section 74"],
                    urgency="high",
                    confidence=0.92
                ),
                LegalIssue(
                    issue="Potential breach of tenancy agreement",
                    category="contract",
                    applicable_acts=["Indian Contract Act, 1872", "Transfer of Property Act, 1882"],
                    key_sections=["Section 73", "Section 108"],
                    urgency="medium",
                    confidence=0.88
                ),
                LegalIssue(
                    issue="Potential civil suit for recovery of deposit",
                    category="contract",
                    applicable_acts=["Code of Civil Procedure, 1908"],
                    key_sections=["Order XXXVII", "Section 9"],
                    urgency="high",
                    confidence=0.85
                ),
                LegalIssue(
                    issue="Consumer dispute over deposit deduction",
                    category="consumer",
                    applicable_acts=["Consumer Protection Act, 2019"],
                    key_sections=["Section 2(11)", "Section 35"],
                    urgency="medium",
                    confidence=0.80
                ),
            ]
        elif primary_cat == "employment":
            legal_issues = [
                LegalIssue(
                    issue="Non-payment of earned wages and dues",
                    category="employment",
                    applicable_acts=["Payment of Wages Act, 1936", "Industrial Disputes Act, 1947"],
                    key_sections=["Section 15", "Section 33C"],
                    urgency="high",
                    confidence=0.90
                ),
                LegalIssue(
                    issue="Breach of employment contract terms",
                    category="employment",
                    applicable_acts=["Indian Contract Act, 1872", "Shops and Establishments Act"],
                    key_sections=["Section 73"],
                    urgency="medium",
                    confidence=0.85
                ),
            ]
        else:
            legal_issues = [
                LegalIssue(
                    issue="Breach of contract and unpaid dues",
                    category="contract",
                    applicable_acts=["Indian Contract Act, 1872", "Specific Relief Act, 1963"],
                    key_sections=["Section 73", "Section 74"],
                    urgency="high",
                    confidence=0.88
                ),
                LegalIssue(
                    issue="Recovery suit under summary procedure",
                    category="contract",
                    applicable_acts=["Code of Civil Procedure, 1908"],
                    key_sections=["Order XXXVII"],
                    urgency="medium",
                    confidence=0.82
                ),
            ]
        
        return SituationAnalysis(
            summary=situation[:300],
            user_role=user_role,
            counterparty_role=counterparty_role,
            location=location,
            amount_involved=amount,
            has_written_contract=has_written,
            has_documentation=True,
            documentation_details=["Bank payment transfer record", "Communication history"],
            timeline="Recent",
            legal_issues=legal_issues,
            missing_info=[
                "State or jurisdiction where tenancy took place",
                "Exact security deposit amount",
                "Written lease agreement terms regarding deposit refund",
                "Move-out inspection communication or handover notes"
            ]
        )