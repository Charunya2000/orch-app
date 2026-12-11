import json
import logging
# import certifi
from pathlib import Path
from typing import Dict, List, Any, Optional

logger = logging.getLogger(__name__)

# Flag to control data source (local files or Cosmos DB)
USE_COSMOS_DB = True  


class ReferenceDataManager:
    """Manages loading and formatting of ROM reference data for LLM prompts"""
    
    def __init__(self, data_dir: str = "data/rom/info", use_cosmos: bool = USE_COSMOS_DB):
        """
        Initialize the reference data manager.
        
        Args:
            data_dir: Directory containing JSON reference files (relative to project root)
            use_cosmos: If True, load from Cosmos DB; if False, load from local files
        """
        self.data_dir = Path(data_dir)
        self.use_cosmos = use_cosmos
        self.product_segmentation = []
        self.application_region = []
        self.suppliers_correlation = []
        self.tshirt_sizing = []
        self.mandatory_teams = ["HPSQE", "Natl-SMG", "Natl-PM"]
        self.client = None  # Shared MongoDB client
        self.load_data()
    
    def load_data(self):
        """Load all reference data files from local or Cosmos DB"""
        if self.use_cosmos:
            self._load_from_cosmos()
        else:
            self._load_from_local_files()
    
    def _load_from_local_files(self):
        """Load all reference data files from local JSON files"""
        logger.info("Loading reference data from local files")
        try:
            # Load product segmentation
            product_seg_path = self.data_dir / "product_segmentation.json"
            if product_seg_path.exists():
                with open(product_seg_path) as f:
                    self.product_segmentation = json.load(f)
                logger.info(f"Loaded product segmentation: {len(self.product_segmentation)} LOBs")
            else:
                logger.warning(f"Product segmentation file not found: {product_seg_path}")
            
            # Load application region mapping
            app_region_path = self.data_dir / "application_region.json"
            if app_region_path.exists():
                with open(app_region_path) as f:
                    self.application_region = json.load(f)
                logger.info(f"Loaded application region mapping: {len(self.application_region)} regions")
            else:
                logger.warning(f"Application region file not found: {app_region_path}")
            
            # Load suppliers correlation
            suppliers_path = self.data_dir / "suppliers_correlation.json"
            if suppliers_path.exists():
                with open(suppliers_path) as f:
                    self.suppliers_correlation = json.load(f)
                logger.info(f"Loaded suppliers correlation: {len(self.suppliers_correlation)} functions")
            else:
                logger.warning(f"Suppliers correlation file not found: {suppliers_path}")
            
            # Load t-shirt sizing
            tshirt_path = self.data_dir / "tshirt_sizing.json"
            if tshirt_path.exists():
                with open(tshirt_path) as f:
                    self.tshirt_sizing = json.load(f)
                logger.info(f"Loaded t-shirt sizing: {len(self.tshirt_sizing)} impact levels")
            else:
                logger.warning(f"T-shirt sizing file not found: {tshirt_path}")
            
            logger.info("Successfully loaded all available reference data files from local storage")
            
        except Exception as e:
            logger.error(f"Error loading reference data from local files: {e}")
            logger.warning("Continuing with empty reference data - LLM will work with reduced context")
    
    def _load_from_cosmos(self):
        """Load all reference data from Cosmos DB"""
        logger.info("Loading reference data from Cosmos DB")
        try:
            from pymongo import MongoClient
            from app.config import Config
            
            # Get configuration
            global_config = Config()
            
            # Get connection details from config
            connection_string = global_config.AZURE_COSMOS_STRING
            db_name = global_config.COSMOS_DB_NAME
            
            if not connection_string:
                logger.error("AZURE_COSMOS_STRING not found in configuration")
                logger.warning("Falling back to local file loading")
                self._load_from_local_files()
                return
            
            # Connect to Cosmos DB with SSL certificate
            client = MongoClient(connection_string) #, tlsCAFile=certifi.where())
            self.client = client  # Store for reuse
            db = client[db_name]
            collection = db["reference_data"]
            
            logger.info(f"Connected to Cosmos DB: {db_name}.reference_data")
            
            # Load product segmentation
            doc = collection.find_one({"_id": "ref_product_segmentation"})
            if doc and "data" in doc:
                self.product_segmentation = doc["data"]
                logger.info(f"✓ Loaded product segmentation from Cosmos: {len(self.product_segmentation)} LOBs")
            else:
                logger.warning("Product segmentation not found in Cosmos DB")
            
            # Load application region
            doc = collection.find_one({"_id": "ref_application_region"})
            if doc and "data" in doc:
                self.application_region = doc["data"]
                logger.info(f"✓ Loaded application region from Cosmos: {len(self.application_region)} regions")
            else:
                logger.warning("Application region not found in Cosmos DB")
            
            # Load suppliers correlation
            doc = collection.find_one({"_id": "ref_suppliers_correlation"})
            if doc and "data" in doc:
                self.suppliers_correlation = doc["data"]
                logger.info(f"✓ Loaded suppliers correlation from Cosmos: {len(self.suppliers_correlation)} functions")
            else:
                logger.warning("Suppliers correlation not found in Cosmos DB")
            
            # Load t-shirt sizing
            doc = collection.find_one({"_id": "ref_tshirt_sizing"})
            if doc and "data" in doc:
                self.tshirt_sizing = doc["data"]
                logger.info(f"✓ Loaded t-shirt sizing from Cosmos: {len(self.tshirt_sizing)} impact levels")
            else:
                logger.warning("T-shirt sizing not found in Cosmos DB")
            
            # Don't close client - keep it for reuse by workflow
            logger.info("Successfully loaded all available reference data from Cosmos DB")
            logger.info("MongoDB client kept open for reuse by other components")
            
        except Exception as e:
            logger.error(f"Error loading reference data from Cosmos DB: {e}")
            logger.warning("Falling back to local file loading")
            # Fallback to local files if Cosmos fails
            self._load_from_local_files()
    
    def get_reference_context_for_llm(self, markets: Optional[List[str]] = None) -> str:
        """
        Format ALL reference data as context for LLM prompt.
        
        This is the MAIN function - it provides all reference data to the LLM
        in a structured, readable format. The LLM will do the intelligent matching.
        
        Args:
            markets: Optional list of markets to highlight multi-region scenarios
                    Example: ["CO", "NCAL", "WA"]
            
        Returns:
            Formatted string containing all reference data for LLM consumption
        """
        context_parts = []
        
        # Header
        context_parts.append("=" * 80)
        context_parts.append("REFERENCE DATA FOR ROM ESTIMATION")
        context_parts.append("Use this data to guide your analysis and ensure comprehensive coverage")
        context_parts.append("=" * 80)
        
        # Note: We no longer pre-filter or alert based on markets parameter
        # The LLM will analyze the project details and determine which systems are needed
        
        # 1. Product Segmentation (LOB Guide)
        if self.product_segmentation:
            context_parts.append("\n" + "─" * 80)
            context_parts.append("1. PRODUCT SEGMENTATION & LINE OF BUSINESS (LOB) GUIDE")
            context_parts.append("─" * 80)
            context_parts.append("Use this to identify which LOB(s) the project belongs to.")
            context_parts.append("Match project keywords to productKeywords and termsToLookFor.")
            context_parts.append("")
            context_parts.append(json.dumps(self.product_segmentation, indent=2))
        else:
            logger.debug("Product segmentation data not available")
        
        # 2. Regional System Mappings
        if self.application_region:
            context_parts.append("\n" + "─" * 80)
            context_parts.append("2. REGIONAL SYSTEM MAPPINGS")
            context_parts.append("─" * 80)
            context_parts.append("Use this to determine which systems apply based on project markets/regions.")
            context_parts.append("")
            context_parts.append("IMPORTANT ANALYSIS INSTRUCTIONS:")
            context_parts.append("- Analyze the project description to identify which markets/regions are involved")
            context_parts.append("- For EACH region mentioned, determine which systems are needed based on the mappings below")
            context_parts.append("- Consider the project scope: does it need membership, benefits, claims, care delivery, digital systems?")
            context_parts.append("- Create separate ROM items for EACH distinct regional system")
            context_parts.append("- Example: If project involves NCAL + CO for membership changes:")
            context_parts.append("    * NCAL → FS Membership Team")
            context_parts.append("    * CO → CM Membership Team (or KPMC if after 12/31/2026)")
            context_parts.append("")
            context_parts.append("DATE-BASED TRANSITIONS:")
            context_parts.append("- CO, GA, HI, NW: CM → KPMC (transition date: 12/31/2026)")
            context_parts.append("- MAS: TMS → KPMC (transition date: 12/31/2026)")
            context_parts.append("- If project date is AFTER 12/31/2026, use KPMC for these regions")
            context_parts.append("- If project date is BEFORE 12/31/2026, use CM/TMS respectively")
            context_parts.append("")
            context_parts.append("CASE-BY-CASE ANALYSIS:")
            context_parts.append("Each project is unique. Analyze the specific requirements and determine:")
            context_parts.append("1. Which regions are explicitly or implicitly involved")
            context_parts.append("2. Which system categories apply (membership, benefits, claims, etc.)")
            context_parts.append("3. Which specific systems from the mappings below are needed")
            context_parts.append("4. Whether to consolidate or separate systems based on project scope")
            context_parts.append("")
            context_parts.append(json.dumps(self.application_region, indent=2))
        else:
            logger.debug("Application region data not available")
        
        # 3. Supplier Correlations
        if self.suppliers_correlation:
            context_parts.append("\n" + "─" * 80)
            context_parts.append("3. SUPPLIER SYSTEMS & FUNCTION CORRELATIONS")
            context_parts.append("─" * 80)
            context_parts.append("Use this to identify relevant supplier systems based on project keywords.")
            context_parts.append("Match 'indicationForInclusion' keywords from project description.")
            context_parts.append("")
            context_parts.append("NOTE: Items marked 'Not to include in IT ROMs' or 'not an IT cost'")
            context_parts.append("should NOT be included in ROM estimates.")
            context_parts.append("")
            context_parts.append(json.dumps(self.suppliers_correlation, indent=2))
        else:
            logger.debug("Suppliers correlation data not available")
        
        # 4. T-Shirt Sizing Guide
        if self.tshirt_sizing:
            context_parts.append("\n" + "─" * 80)
            context_parts.append("4. T-SHIRT SIZING GUIDE (IMPACT-BASED ESTIMATION)")
            context_parts.append("─" * 80)
            context_parts.append("Use this guide when:")
            context_parts.append("- Historical ROM data is limited or unavailable")
            context_parts.append("- Project scope is not well defined")
            context_parts.append("- Quick ballpark estimates are needed")
            context_parts.append("- User explicitly requests t-shirt sizing approach")
            context_parts.append("")
            context_parts.append("Match project complexity and scope to the appropriate impact level:")
            context_parts.append("")
            context_parts.append(json.dumps(self.tshirt_sizing, indent=2))
            context_parts.append("")
            context_parts.append("USAGE INSTRUCTIONS:")
            context_parts.append("1. Assess the project scope and complexity")
            context_parts.append("2. Match to the closest impact level (Low/Medium/High/Mega)")
            context_parts.append("3. Use the cost range as guidance for ROM estimates")
            context_parts.append("4. Reference the examples to validate your assessment")
            context_parts.append("5. Consider the effort hours as a cross-check")
        else:
            logger.debug("T-shirt sizing data not available")
        
        # 5. Mandatory Teams
        context_parts.append("\n" + "─" * 80)
        context_parts.append("5. MANDATORY TEAMS (MUST BE INCLUDED IN EVERY ROM)")
        context_parts.append("─" * 80)
        context_parts.append("The following three teams MUST be included in EVERY ROM estimate:")
        for team in self.mandatory_teams:
            context_parts.append(f"  ✓ {team}")
        context_parts.append("")
        context_parts.append("These teams provide oversight, quality assurance, and program")
        context_parts.append("management for all Kaiser Permanente IT initiatives.")
        
        # Footer
        context_parts.append("\n" + "=" * 80)
        context_parts.append("END OF REFERENCE DATA")
        context_parts.append("=" * 80)
        
        return "\n".join(context_parts)
    
    def ensure_mandatory_teams(self, rom_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        VALIDATION ONLY: Ensure mandatory teams are present.
        This is a safety net - the LLM should include these based on the prompt.
        
        Args:
            rom_items: List of ROM item dictionaries from LLM output
            
        Returns:
            List of ROM items with mandatory teams added if missing
        """
        if not rom_items:
            logger.warning("Empty ROM items list provided for mandatory team validation")
            return rom_items
        
        # Extract existing team names (case-insensitive)
        existing_teams = {
            item.get("application_team", "").upper() 
            for item in rom_items
        }
        
        added_teams = []
        
        for team in self.mandatory_teams:
            # Check if team exists (case-insensitive, partial match)
            # This handles variations like "HPSQE Team", "HPSQE - Testing", etc.
            if not any(team.upper() in existing_team for existing_team in existing_teams):
                # Calculate next sequential number
                next_s_no = str(len(rom_items) + 1)
                
                # Add missing mandatory team with default estimate
                rom_items.append({
                    "s_no": next_s_no,
                    "application_team": team,
                    "high_level_rom_k": "$10K",
                    "estimating_assumptions": (
                        f"{team} provides standard project support including oversight, "
                        "quality assurance, and program management as required for all "
                        "Kaiser Permanente IT initiatives (auto-added for compliance)."
                    )
                })
                added_teams.append(team)
                logger.warning(f"Auto-added mandatory team: {team} (not found in LLM output)")
        
        if added_teams:
            logger.info(f"Added {len(added_teams)} mandatory teams: {', '.join(added_teams)}")
        else:
            logger.info("All mandatory teams present in ROM - no additions needed")
        
        return rom_items
    
    def is_data_loaded(self) -> bool:
        """
        Check if reference data was successfully loaded.
        
        Returns:
            True if at least one reference file was loaded, False otherwise
        """
        return bool(
            self.product_segmentation or 
            self.application_region or 
            self.suppliers_correlation or
            self.tshirt_sizing
        )
    
    def get_data_status(self) -> Dict[str, bool]:
        """
        Get the loading status of each reference data file.
        
        Returns:
            Dictionary with file names as keys and loading status as values
        """
        return {
            "product_segmentation": bool(self.product_segmentation),
            "application_region": bool(self.application_region),
            "suppliers_correlation": bool(self.suppliers_correlation),
            "tshirt_sizing": bool(self.tshirt_sizing)
        }


# This ensures reference data is loaded only once when the module is imported
try:
    reference_data_manager = ReferenceDataManager()
    logger.info("Reference data manager initialized successfully")
    
    # Log data status
    status = reference_data_manager.get_data_status()
    logger.info(f"Reference data status: {status}")
    
except Exception as e:
    logger.error(f"Failed to initialize reference data manager: {e}")
    # Create instance anyway to avoid import errors
    reference_data_manager = ReferenceDataManager()
    logger.warning("Reference data manager created with empty data")
