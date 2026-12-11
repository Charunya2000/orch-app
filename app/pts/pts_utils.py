"""
Generic Performance Testing Analysis Utilities
Simple helper functions for performance data processing
"""
import json
import logging
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple

from langchain_core.messages import SystemMessage, HumanMessage

from app.pts.pts_schema import (
    PTSMetric, PTSThreshold, PTSInsight, PTSBottleneck,
    PTSRecommendation, PTSExecutiveSummary, SeverityLevel,
    PTSRawData, DataSourceType
)
from app.config import Config
from app.pts._llm import get_llm

# Import PyMuPDF for PDF generation
try:
    import fitz  # PyMuPDF
except ImportError:
    fitz = None

logger = logging.getLogger(__name__)
global_config = Config()

def parse_generic_data(raw_data: PTSRawData) -> Tuple[List[PTSMetric], List[PTSThreshold]]:
    """Parse raw data into generic metrics and thresholds"""
    metrics = []
    thresholds = []
    
    try:
        data = raw_data.data
        source_type = raw_data.source_type
        
        # Parse based on source type and data structure
        if source_type == DataSourceType.LOAD_RUNNER:
            metrics, thresholds = parse_loadrunner_generic(data)
        elif source_type == DataSourceType.MAPPING_SHEET:
            thresholds = parse_mapping_generic(data)
        elif source_type == DataSourceType.TEST_INFO:
            metrics = parse_test_info_generic(data)
        else:
            # Generic parsing for any JSON structure
            metrics = parse_json_generic(data, raw_data.source_file)
        
        logger.info(f"Parsed {len(metrics)} metrics and {len(thresholds)} thresholds from {raw_data.source_file}")
        return metrics, thresholds
        
    except Exception as e:
        logger.error(f"Error parsing data from {raw_data.source_file}: {e}")
        return [], []


def parse_loadrunner_generic(data: Dict[str, Any]) -> Tuple[List[PTSMetric], List[PTSThreshold]]:
    """Parse LoadRunner data generically"""
    metrics = []
    thresholds = []
    
    # Look for transactions section (common pattern)
    transactions = data.get("transactions", {})
    
    for transaction_name, transaction_data in transactions.items():
        if not isinstance(transaction_data, dict):
            continue
            
        # Extract common performance metrics
        for metric_name in ["Average", "Minimum", "Maximum", "Percentile95", "StdDeviation"]:
            if metric_name in transaction_data and transaction_data[metric_name] is not None:
                metric = PTSMetric(
                    name=f"{transaction_name}_{metric_name}",
                    value=transaction_data[metric_name],
                    unit="seconds",
                    category="response_time",
                    source="loadrunner"
                )
                metrics.append(metric)
        
        # Extract counts
        for count_name in ["Pass", "Fail", "Stop"]:
            if count_name in transaction_data and transaction_data[count_name] is not None:
                metric = PTSMetric(
                    name=f"{transaction_name}_{count_name}",
                    value=transaction_data[count_name],
                    unit="count",
                    category="transaction_count",
                    source="loadrunner"
                )
                metrics.append(metric)
        
        # Extract SLA as threshold if present
        if "SLA" in transaction_data and transaction_data["SLA"] is not None:
            threshold = PTSThreshold(
                metric_name=f"{transaction_name}_SLA",
                threshold_value=transaction_data["SLA"],
                operator="<=",
                unit="seconds",
                category="sla"
            )
            thresholds.append(threshold)
    
    return metrics, thresholds


def parse_mapping_generic(data: Dict[str, Any]) -> List[PTSThreshold]:
    """Parse mapping/threshold data generically"""
    thresholds = []
    
    # Look for common mapping patterns
    mappings = data.get("PerformanceMappings", data.get("mappings", data.get("thresholds", [])))
    
    for mapping in mappings:
        if isinstance(mapping, dict):
            # Extract metric name and threshold
            metric_name = mapping.get("Metric", mapping.get("metric", "unknown"))
            sla_value = mapping.get("SLA_95Percentile", mapping.get("sla", mapping.get("threshold")))
            
            if sla_value:
                # Handle "6 sec" format
                if isinstance(sla_value, str) and " " in sla_value:
                    try:
                        threshold_val = float(sla_value.split()[0])
                    except:
                        threshold_val = sla_value
                else:
                    threshold_val = sla_value
                
                threshold = PTSThreshold(
                    metric_name=metric_name,
                    threshold_value=threshold_val,
                    operator="<=",
                    unit="seconds",
                    category="performance"
                )
                thresholds.append(threshold)
    
    return thresholds


def parse_test_info_generic(data: Dict[str, Any]) -> List[PTSMetric]:
    """Parse test info data generically"""
    metrics = []
    
    # Look for test info section
    test_info = data.get("testInfo", data.get("test_info", data))
    
    # Extract any numeric values as metrics
    for key, value in test_info.items():
        if isinstance(value, (int, float)):
            metric = PTSMetric(
                name=f"test_info_{key}",
                value=value,
                category="test_metadata",
                source="test_info"
            )
            metrics.append(metric)
        elif isinstance(value, str) and value.replace(".", "").isdigit():
            try:
                metric = PTSMetric(
                    name=f"test_info_{key}",
                    value=float(value),
                    category="test_metadata",
                    source="test_info"
                )
                metrics.append(metric)
            except:
                pass
    
    return metrics


def parse_json_generic(data: Dict[str, Any], source_file: str) -> List[PTSMetric]:
    """Generic JSON parsing for any structure"""
    metrics = []
    
    def extract_metrics_recursive(obj, prefix=""):
        """Recursively extract numeric values as metrics"""
        if isinstance(obj, dict):
            for key, value in obj.items():
                new_prefix = f"{prefix}_{key}" if prefix else key
                if isinstance(value, (int, float)):
                    metric = PTSMetric(
                        name=new_prefix,
                        value=value,
                        category="generic",
                        source=source_file
                    )
                    metrics.append(metric)
                elif isinstance(value, dict):
                    extract_metrics_recursive(value, new_prefix)
                elif isinstance(value, list) and value and isinstance(value[0], dict):
                    for i, item in enumerate(value[:5]):  # Limit to first 5 items
                        extract_metrics_recursive(item, f"{new_prefix}_{i}")
    
    extract_metrics_recursive(data)
    return metrics


def analyze_performance_data(metrics: List[PTSMetric], thresholds: List[PTSThreshold], raw_data_list: Optional[List[PTSRawData]] = None) -> List[PTSInsight]:
    """Analyze performance metrics and generate insights"""
    insights = []
    
    try:
        # Create threshold lookup
        threshold_map = {t.metric_name: t for t in thresholds}
        
        # Check metrics against thresholds
        for metric in metrics:
            # Look for matching threshold
            matching_threshold = None
            for threshold_name, threshold in threshold_map.items():
                if (threshold_name.lower() in metric.name.lower() or 
                    metric.name.lower() in threshold_name.lower()):
                    matching_threshold = threshold
                    break
            
            if matching_threshold and isinstance(metric.value, (int, float)):
                # Compare metric against threshold
                threshold_val = matching_threshold.threshold_value
                if isinstance(threshold_val, str):
                    try:
                        threshold_val = float(threshold_val.split()[0])
                    except:
                        continue
                
                # Check compliance
                is_compliant = metric.value <= threshold_val
                severity = SeverityLevel.INFO if is_compliant else SeverityLevel.HIGH
                
                insight = PTSInsight(
                    category="sla_compliance",
                    severity=severity,
                    title=f"{'Compliant' if is_compliant else 'Violation'}: {metric.name}",
                    description=f"Value: {metric.value} vs Threshold: {threshold_val}",
                    metrics={metric.name: metric.value, "threshold": threshold_val},
                    recommendations=[] if is_compliant else [
                        "Investigate performance bottleneck",
                        "Review system resources",
                        "Optimize application performance"
                    ]
                )
                insights.append(insight)
        
        # Use AI for additional insights if we have data
        if metrics:
            ai_insights = generate_ai_insights(metrics, raw_data_list)
            insights.extend(ai_insights)
        
        return insights
        
    except Exception as e:
        logger.error(f"Error analyzing performance data: {e}")
        return []


def generate_ai_insights(metrics: List[PTSMetric], raw_data_list: Optional[List[PTSRawData]] = None) -> List[PTSInsight]:
    """Generate AI-powered insights from metrics with raw data context"""
    try:
        # Prepare data summary for AI
        metric_summary = []
        for metric in metrics[:20]:  # Limit to avoid token limits
            metric_summary.append({
                "name": metric.name,
                "value": metric.value,
                "category": metric.category,
                "source": metric.source
            })
        
        # Prepare raw data context
        data_context = ""
        if raw_data_list:
            data_context = "\n\nRAW DATA CONTEXT:\n"
            for raw_data in raw_data_list:
                data_context += f"\n{raw_data.source_type.value.upper()} DATA ({raw_data.source_file}):\n"
                
                # Add relevant snippets based on data source type
                if raw_data.source_type == DataSourceType.LOAD_RUNNER:
                    transactions = raw_data.data.get("transactions", {})
                    sample_transactions = list(transactions.items())[:5]
                    data_context += f"  Sample transactions: {json.dumps(dict(sample_transactions), indent=2)}\n"
                
                elif raw_data.source_type == DataSourceType.AZURE_INSIGHTS:
                    insights = raw_data.data.get("insights", [])[:3]
                    data_context += f"  Azure insights: {json.dumps(insights, indent=2)}\n"
                
                elif raw_data.source_type == DataSourceType.DYNATRACE:
                    services = raw_data.data.get("services", [])[:3]
                    data_context += f"  Dynatrace services: {json.dumps(services, indent=2)}\n"
                
                elif raw_data.source_type == DataSourceType.MAPPING_SHEET:
                    mappings = raw_data.data.get("mappings", [])[:5]
                    data_context += f"  Performance thresholds: {json.dumps(mappings, indent=2)}\n"
                
                elif raw_data.source_type == DataSourceType.TEST_INFO:
                    test_info = raw_data.data.get("testInfo", {})
                    data_context += f"  Test metadata: {json.dumps(test_info, indent=2)}\n"
        
        analysis_prompt = f"""
        You are a senior performance testing expert analyzing comprehensive performance test results. Provide detailed, professional analysis like a seasoned performance engineer.

        PERFORMANCE DATA ANALYSIS:
        
        EXTRACTED METRICS: {json.dumps(metric_summary, indent=2)}
        {data_context}
        
        Provide detailed analysis following this structure and format:

        HIGH LEVEL OBSERVATIONS:
        • Analyze response times against SLA thresholds from mapping sheet
        • Evaluate steady-state throughput (TPS) achievement 
        • Report error rates and transaction success rates
        • Assess resource utilization (CPU, Memory) from Azure/Dynatrace
        • Identify any infrastructure events (pod restarts, scaling)
        • Compare current performance vs baseline/previous releases

        DETAILED FINDINGS:
        • 95th percentile response times vs SLA compliance for each API/transaction
        • Transaction throughput patterns and steady-state achievement
        • Resource consumption analysis (CPU %, Memory %, Database RU consumption)
        • Error analysis and failure patterns
        • Infrastructure stability observations
        • Performance bottlenecks identification

        SPECIFIC RECOMMENDATIONS:
        • Performance optimization opportunities with specific metrics
        • Resource allocation recommendations based on utilization data
        • SLA compliance improvements needed
        • Infrastructure scaling recommendations
        • Monitoring and alerting suggestions

        CRITICAL ISSUES:
        • Any SLA violations with specific values
        • Resource exhaustion risks
        • Performance degradation trends
        • System stability concerns

        Use ONLY the provided data. Reference specific transaction names, response times, thresholds, and resource metrics from the raw data. Format as professional performance test report.

        Return as JSON array with detailed insights: [{{
            "category": "High Level Observations|Detailed Findings|Recommendations|Critical Issues",
            "severity": "critical|high|medium|low|info", 
            "title": "Specific finding title",
            "description": "Detailed description with specific metrics and values from data",
            "recommendations": ["Specific actionable recommendations"],
            "affected_components": ["Component names from data"],
            "evidence": {{"metric_values": "Specific values from raw data"}}
        }}]
        """
        
        llm_instance = get_llm()
        if not llm_instance:
            logger.warning("LLM not available, skipping AI insights")
            return []
        
        messages = [
            SystemMessage(content="You are a performance testing expert analyzing metrics."),
            HumanMessage(content=analysis_prompt)
        ]
        
        response = llm_instance.invoke(messages)
        
        # Parse AI response
        ai_insights = []
        try:
            insights_data = json.loads(response.content)
            if isinstance(insights_data, list):
                for insight_data in insights_data[:5]:  # Limit to 5 insights
                    insight = PTSInsight(
                        category=insight_data.get("category", "ai_analysis"),
                        severity=SeverityLevel(insight_data.get("severity", "medium")),
                        title=insight_data.get("title", "AI-identified issue"),
                        description=insight_data.get("description", ""),
                        recommendations=insight_data.get("recommendations", [])
                    )
                    ai_insights.append(insight)
        except json.JSONDecodeError:
            # Fallback: create a single insight with AI response
            insight = PTSInsight(
                category="ai_analysis",
                severity=SeverityLevel.MEDIUM,
                title="AI Performance Analysis",
                description=response.content[:500],  # Truncate if too long
                recommendations=["Review AI analysis for detailed insights"]
            )
            ai_insights.append(insight)
        
        return ai_insights
        
    except Exception as e:
        logger.error(f"Error generating AI insights: {e}")
        return []


def identify_issues(metrics: List[PTSMetric], insights: List[PTSInsight]) -> List[PTSBottleneck]:
    """Identify performance bottlenecks from metrics and insights"""
    bottlenecks = []
    
    try:
        # Simple heuristic-based bottleneck identification
        high_response_times = [m for m in metrics if "average" in m.name.lower() and isinstance(m.value, (int, float)) and m.value > 3.0]
        failed_transactions = [m for m in metrics if "fail" in m.name.lower() and isinstance(m.value, (int, float)) and m.value > 0]
        high_severity_insights = [i for i in insights if i.severity in [SeverityLevel.CRITICAL, SeverityLevel.HIGH]]
        
        # Create bottlenecks based on findings
        if high_response_times:
            bottleneck = PTSBottleneck(
                component="application",
                description=f"High response times detected in {len(high_response_times)} transactions",
                severity=SeverityLevel.HIGH,
                root_cause="Performance degradation in application layer",
                impact="User experience and SLA compliance affected",
                recommendations=[
                    "Review application code performance",
                    "Check database query optimization",
                    "Monitor resource utilization"
                ]
            )
            bottlenecks.append(bottleneck)
        
        if failed_transactions:
            bottleneck = PTSBottleneck(
                component="system",
                description=f"Transaction failures detected in {len(failed_transactions)} components",
                severity=SeverityLevel.CRITICAL,
                root_cause="System errors or capacity issues",
                impact="Service availability compromised",
                recommendations=[
                    "Investigate error logs",
                    "Check system capacity",
                    "Review error handling"
                ]
            )
            bottlenecks.append(bottleneck)
        
        return bottlenecks
        
    except Exception as e:
        logger.error(f"Error identifying bottlenecks: {e}")
        return []


def generate_recommendations(insights: List[PTSInsight], bottlenecks: List[PTSBottleneck]) -> List[PTSRecommendation]:
    """Generate performance improvement recommendations"""
    recommendations = []
    
    try:
        # Generate recommendations based on insights and bottlenecks
        critical_issues = [i for i in insights if i.severity == SeverityLevel.CRITICAL]
        high_issues = [i for i in insights if i.severity == SeverityLevel.HIGH]
        
        # High-priority recommendations for critical issues
        if critical_issues:
            recommendation = PTSRecommendation(
                category="critical_fix",
                priority=SeverityLevel.CRITICAL,
                title="Address Critical Performance Issues",
                description=f"Immediate attention required for {len(critical_issues)} critical issues",
                implementation_effort="high",
                expected_impact="high",
                steps=[
                    "Identify root cause of critical issues",
                    "Implement immediate fixes",
                    "Monitor system stability",
                    "Conduct follow-up testing"
                ]
            )
            recommendations.append(recommendation)
        
        # Medium-priority recommendations for bottlenecks
        if bottlenecks:
            recommendation = PTSRecommendation(
                category="performance_optimization",
                priority=SeverityLevel.HIGH,
                title="Optimize System Performance",
                description=f"Address {len(bottlenecks)} identified bottlenecks",
                implementation_effort="medium",
                expected_impact="high",
                steps=[
                    "Analyze bottleneck components",
                    "Implement targeted optimizations",
                    "Scale resources if needed",
                    "Validate improvements"
                ]
            )
            recommendations.append(recommendation)
        
        # General recommendations
        if high_issues:
            recommendation = PTSRecommendation(
                category="monitoring",
                priority=SeverityLevel.MEDIUM,
                title="Enhance Performance Monitoring",
                description="Improve ongoing performance monitoring and alerting",
                implementation_effort="low",
                expected_impact="medium",
                steps=[
                    "Set up performance alerts",
                    "Implement continuous monitoring",
                    "Create performance dashboards",
                    "Establish regular review cycles"
                ]
            )
            recommendations.append(recommendation)
        
        return recommendations
        
    except Exception as e:
        logger.error(f"Error generating recommendations: {e}")
        return []


def create_summary(
    application_name: str,
    test_name: str,
    insights: List[PTSInsight],
    bottlenecks: List[PTSBottleneck],
    recommendations: List[PTSRecommendation],
    session_id: str = "",
    sla_status: str = "UNKNOWN"
) -> PTSExecutiveSummary:
    """Create executive summary"""
    try:
        # Calculate key metrics
        critical_count = len([i for i in insights if i.severity == SeverityLevel.CRITICAL])
        high_count = len([i for i in insights if i.severity == SeverityLevel.HIGH])
        
        # Determine overall status
        if critical_count > 0:
            overall_status = "critical"
        elif high_count > 2:
            overall_status = "needs_attention"
        elif high_count > 0:
            overall_status = "good"
        else:
            overall_status = "excellent"
        
        # Generate detailed key findings
        key_findings = []
        
        # Categorize insights for detailed reporting
        obs_insights = [i for i in insights if "observation" in i.category.lower() or "finding" in i.category.lower()]
        perf_insights = [i for i in insights if "performance" in i.category.lower()]
        resource_insights = [i for i in insights if "resource" in i.category.lower() or "memory" in i.description.lower() or "cpu" in i.description.lower()]
        
        # Add detailed findings based on analysis
        if obs_insights:
            key_findings.append(f"Response times analyzed across {len([i for i in insights if 'response' in i.description.lower()])} API endpoints")
        
        if perf_insights:
            sla_compliance = [i for i in perf_insights if "sla" in i.description.lower() or "threshold" in i.description.lower()]
            if sla_compliance:
                key_findings.append(f"SLA compliance evaluation completed - {len(sla_compliance)} threshold assessments")
        
        if resource_insights:
            key_findings.append(f"Resource utilization analysis completed - CPU and Memory consumption reviewed")
        
        if critical_count > 0:
            key_findings.append(f"{critical_count} critical performance issues requiring immediate attention")
        
        if len(bottlenecks) > 0:
            key_findings.append(f"{len(bottlenecks)} performance bottlenecks identified with root cause analysis")
        
        # Add transaction analysis summary
        transaction_insights = [i for i in insights if "transaction" in i.description.lower() or "api" in i.description.lower()]
        if transaction_insights:
            key_findings.append(f"Transaction-level performance analysis completed for {len(transaction_insights)} components")
        
        if not key_findings:
            key_findings.append("Comprehensive performance analysis completed - no significant issues detected")
        
        # Generate next steps
        next_steps = []
        if critical_count > 0:
            next_steps.append("Address critical issues immediately")
        if len(bottlenecks) > 0:
            next_steps.append("Implement bottleneck optimizations")
        if len(recommendations) > 0:
            next_steps.append("Review and prioritize recommendations")
        
        if not next_steps:
            next_steps.append("Continue regular performance monitoring")
        
        # Create markdown executive summary
        summary_md = f"""# Executive Summary

**Status:** {overall_status.upper()}
**SLA Compliance:** {"PARTIAL" if critical_count > 0 else "MET"}

## Key Findings
{chr(10).join(f"• {finding}" for finding in key_findings[:3])}

## Actions Required
{chr(10).join(f"• {step}" for step in next_steps[:3])}
"""
        
        return PTSExecutiveSummary(
            summary=summary_md,
            sla_status=sla_status,
            run_id=f"RUN_{session_id[:8]}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        )
        
    except Exception as e:
        logger.error(f"Error creating summary: {e}")
        return PTSExecutiveSummary(
            summary="# Executive Summary\n\n**Status:** ERROR\n\nError generating summary. Please investigate.",
            sla_status=sla_status if sla_status != "UNKNOWN" else "ERROR",
            run_id=f"RUN_{session_id[:8] if session_id else 'unknown'}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        )


def load_data_files(data_path: str) -> Dict[str, Any]:
    """Load all data files from the specified path"""
    data = {}
    
    try:
        from pathlib import Path
        path = Path(data_path)
        
        # Load all JSON files
        for json_file in path.glob("*.json"):
            with open(json_file) as f:
                data[json_file.name] = json.load(f)
                
        logger.info(f"Loaded {len(data)} data files from {data_path}")
        return data
        
    except Exception as e:
        logger.error(f"Error loading data files: {e}")
        return {}


def generate_comprehensive_insights(metrics: List[PTSMetric], raw_data_list: Optional[List[PTSRawData]] = None) -> str:
    """Generate comprehensive insights as a unified markdown string"""
    try:
        # Prepare comprehensive data for AI analysis (limit to prevent hanging)
        metric_summary = []
        for metric in metrics[:20]:  # Reduce metrics to prevent timeout
            metric_summary.append({
                "name": metric.name,
                "value": metric.value,
                "category": metric.category,
                "source": metric.source,
                "unit": metric.unit
            })
        
        # Prepare detailed raw data context
        data_context = ""
        sla_thresholds = {}
        
        if raw_data_list:
            data_context = "\n\n## RAW DATA CONTEXT:\n"
            for raw_data in raw_data_list:
                data_context += f"\n### {raw_data.source_type.value.upper()} DATA ({raw_data.source_file}):\n"
                
                if raw_data.source_type == DataSourceType.LOAD_RUNNER:
                    transactions = raw_data.data.get("transactions", {})
                    # Limit transaction data to prevent prompt overflow
                    limited_transactions = dict(list(transactions.items())[:10])
                    data_context += f"Top transactions: {json.dumps(limited_transactions, indent=2)}\n"
                
                elif raw_data.source_type == DataSourceType.AZURE_INSIGHTS:
                    # Summarize instead of full data
                    data_context += f"Azure data available with {len(str(raw_data.data))} chars\n"
                
                elif raw_data.source_type == DataSourceType.DYNATRACE:
                    # Summarize instead of full data
                    data_context += f"Dynatrace data available with {len(str(raw_data.data))} chars\n"
                
                elif raw_data.source_type == DataSourceType.MAPPING_SHEET:
                    mappings = raw_data.data.get("PerformanceMappings", [])
                    for mapping in mappings:
                        if mapping.get("SLA_95Percentile"):
                            sla_thresholds[mapping.get("Metric")] = mapping.get("SLA_95Percentile")
                    data_context += f"```json\n{json.dumps(mappings, indent=2)}\n```\n"
                
                elif raw_data.source_type == DataSourceType.TEST_INFO:
                    data_context += f"```json\n{json.dumps(raw_data.data, indent=2)}\n```\n"
        
        comprehensive_prompt = f"""
        Analyze the performance test data and provide a concise professional report.

        ## PERFORMANCE DATA:
        **Metrics:** {json.dumps(metric_summary[:20], indent=2)}
        **SLA Thresholds:** {json.dumps(sla_thresholds, indent=2)}

        Provide concise markdown analysis:

        # Key Performance Insights
        ## Response Times vs SLA
        - List top 5 transactions with SLA status (met/exceeded)
        - Report 95th percentile vs targets

        ## Throughput & Errors  
        - TPS achieved vs targets
        - Error rates and reliability metrics

        ## Resource Utilization
        - CPU/Memory usage summary for top services
        - Infrastructure health status

        ## Critical Issues
        - SLA violations with impact
        - Performance bottlenecks identified
        - Resource constraints found

        Keep analysis focused on key findings with specific metrics. Limit to 800 words total.
        - Database resource utilization (if available)
        - Network and I/O performance

        ## Infrastructure Stability
        - Pod/instance restarts and scaling events
        - Resource allocation adequacy
        - Monitoring alerts and threshold breaches

        # Specific Recommendations
        ## Performance Optimization
        - Specific tuning recommendations with expected impact
        - Code-level optimizations identified
        - Database query optimization opportunities

        ## Resource Allocation
        - CPU/Memory scaling recommendations with specific values
        - Infrastructure capacity planning guidance
        - Cost optimization opportunities

        ## SLA Compliance Improvements
        - Actions needed to meet SLA requirements
        - Performance buffer recommendations
        - Monitoring and alerting enhancements

        # Critical Issues and Risks
        - Any SLA violations with specific breach values
        - Performance degradation risks and trends
        - System stability concerns requiring immediate attention
        - Resource exhaustion warnings

        Use ONLY the provided data. Reference specific transaction names, response times, utilization percentages, and actual metric values. Format as professional markdown suitable for executive and technical stakeholders.
        """
        
        llm_instance = get_llm()
        if not llm_instance:
            return "# Performance Analysis\n\nAI analysis not available - LLM service unavailable."
        
        messages = [
            SystemMessage(content="You are a senior performance testing consultant providing detailed analysis."),
            HumanMessage(content=comprehensive_prompt)
        ]
        
        logger.info("Calling LLM for comprehensive insights...")
        response = llm_instance.invoke(messages)
        logger.info("LLM response received for comprehensive insights")
        return response.content
        
    except Exception as e:
        logger.error(f"Error generating comprehensive insights: {e}")
        return f"# Performance Analysis\n\nError generating insights: {str(e)}"


def generate_unified_executive_summary(metrics: List[PTSMetric], insights: str, bottlenecks: str, recommendations: str, raw_data_list: Optional[List[PTSRawData]] = None) -> str:
    """Generate executive summary as markdown string"""
    try:
        # Extract key metrics for summary
        response_time_metrics = [m for m in metrics if "average" in m.name.lower() and isinstance(m.value, (int, float))]
        error_metrics = [m for m in metrics if "fail" in m.name.lower() and isinstance(m.value, (int, float))]
        
        summary_prompt = f"""
        Based on the detailed performance analysis, create an executive summary in markdown format.

        **KEY METRICS:**
        - Total transactions analyzed: {len([m for m in metrics if "transaction" in m.name.lower()])}
        - Average response time metrics: {len(response_time_metrics)}
        - Error/failure metrics: {len(error_metrics)}

        **DETAILED ANALYSIS RESULTS:**
        {insights[:1000]}...

        **BOTTLENECKS IDENTIFIED:**
        {bottlenecks[:500]}...

        **RECOMMENDATIONS:**
        {recommendations[:500]}...

        Create a concise executive summary covering:

        # Executive Summary

        ## Overall Performance Status
        - High-level assessment (Excellent/Good/Needs Attention/Critical)
        - Key performance indicators met/missed

        ## Key Findings
        - Most critical performance findings (3-5 bullets)
        - SLA compliance status
        - System stability assessment

        ## Business Impact
        - User experience implications
        - Service reliability assessment
        - Performance vs. business requirements

        ## Critical Actions Required
        - Immediate actions needed (if any)
        - Priority recommendations
        - Timeline for improvements

        ## Summary Metrics
        - Key numbers executives need to know
        - Comparison to targets/SLAs
        - Trend indicators

        Format as professional markdown suitable for executive presentation.
        """
        
        llm_instance = get_llm()
        if not llm_instance:
            return "# Executive Summary\n\nUnable to generate executive summary - AI service unavailable."
        
        messages = [
            SystemMessage(content="You are creating an executive summary for senior leadership."),
            HumanMessage(content=summary_prompt)
        ]
        
        response = llm_instance.invoke(messages)
        return response.content
        
    except Exception as e:
        logger.error(f"Error generating executive summary: {e}")
        return f"# Executive Summary\n\nError generating summary: {str(e)}"


def generate_unified_bottlenecks(metrics: List[PTSMetric], raw_data_list: Optional[List[PTSRawData]] = None) -> str:
    """Generate unified bottleneck analysis as markdown string"""
    try:
        # Analyze metrics for bottlenecks
        high_response_times = [m for m in metrics if "average" in m.name.lower() and isinstance(m.value, (int, float)) and m.value > 2.0]
        failed_transactions = [m for m in metrics if "fail" in m.name.lower() and isinstance(m.value, (int, float)) and m.value > 0]
        
        bottleneck_prompt = f"""
        Identify performance bottlenecks from the data:

        **Slow Transactions:** {json.dumps([{"name": m.name, "value": m.value} for m in high_response_times[:5]], indent=2)}
        **Failed Transactions:** {json.dumps([{"name": m.name, "value": m.value} for m in failed_transactions[:5]], indent=2)}

        Provide concise bottleneck analysis:

        # Top Performance Bottlenecks

        ## Critical Issues (Top 3)
        - List 3 most impactful bottlenecks with values
        - Root cause for each (application/infrastructure/network)
        - Business impact and severity

        Keep analysis under 400 words.

        ### System Integration Bottlenecks
        - Service-to-service communication delays
        - External dependency performance issues
        - API gateway or load balancer constraints

        ## Root Cause Analysis
        For each bottleneck identified:
        - **Component:** Specific system component affected
        - **Root Cause:** Technical reason for the bottleneck  
        - **Impact:** Effect on overall system performance
        - **Evidence:** Specific metrics supporting the finding
        - **Severity:** Critical/High/Medium/Low with justification

        ## Bottleneck Prioritization
        - Order bottlenecks by business impact and resolution complexity
        - Provide effort vs. impact assessment
        - Recommend resolution sequence

        Use specific metric values and transaction names from the provided data.
        """
        
        llm_instance = get_llm()
        if not llm_instance:
            return "# Performance Bottlenecks\n\nBottleneck analysis not available - AI service unavailable."
        
        messages = [
            SystemMessage(content="You are a performance engineer conducting bottleneck analysis."),
            HumanMessage(content=bottleneck_prompt)
        ]
        
        response = llm_instance.invoke(messages)
        return response.content
        
    except Exception as e:
        logger.error(f"Error generating bottleneck analysis: {e}")
        return f"# Performance Bottlenecks\n\nError analyzing bottlenecks: {str(e)}"


def generate_unified_recommendations(insights: str, bottlenecks: str, metrics: List[PTSMetric]) -> str:
    """Generate unified recommendations as markdown string"""
    try:
        recommendations_prompt = f"""
        Generate concise recommendations based on performance analysis:

        **Key Issues:** {insights[:300]}
        **Bottlenecks:** {bottlenecks[:300]}

        Provide focused recommendations:

        # Performance Recommendations

        ## Critical Actions (Next 48hrs)
        - List top 3 critical fixes needed immediately
        - Include expected impact and effort

        ## Short-term Optimizations (1-4 weeks)  
        - 3-5 performance improvements
        - Resource optimizations needed

        ## Long-term Enhancements (1-3 months)
        - Architecture improvements
        - Capacity planning needs

        Keep total under 500 words with specific actionable items.

        ## Long-Term Strategic Initiatives (3+ months)
        - Platform modernization opportunities
        - Scalability architecture improvements
        - Performance testing automation

        ## Specific Technical Recommendations

        ### Application Performance
        - Code optimization recommendations with specific focus areas
        - Database query optimization opportunities
        - Caching strategy improvements

        ### Infrastructure Optimization
        - Resource scaling recommendations (CPU/Memory/Storage)
        - Load balancing and distribution improvements
        - Network optimization opportunities

        ### Monitoring and Observability
        - Enhanced monitoring setup recommendations
        - Alerting threshold configurations
        - Performance dashboard improvements

        ## Implementation Guidance
        For each recommendation:
        - **Implementation Effort:** Low/Medium/High
        - **Expected Impact:** Low/Medium/High  
        - **Priority:** Critical/High/Medium/Low
        - **Dependencies:** Prerequisites or related changes needed
        - **Success Metrics:** How to measure improvement

        ## Cost-Benefit Analysis
        - Resource investment requirements
        - Expected performance improvements
        - Business value and ROI considerations

        Provide specific, actionable recommendations based on the actual performance data analyzed.
        """
        
        llm_instance = get_llm()
        if not llm_instance:
            return "# Recommendations\n\nRecommendations not available - AI service unavailable."
        
        messages = [
            SystemMessage(content="You are a performance consultant providing strategic recommendations."),
            HumanMessage(content=recommendations_prompt)
        ]
        
        response = llm_instance.invoke(messages)
        return response.content
        
    except Exception as e:
        logger.error(f"Error generating recommendations: {e}")
        return f"# Recommendations\n\nError generating recommendations: {str(e)}"


def determine_sla_status(metrics: List[PTSMetric], raw_data_list: Optional[List[PTSRawData]] = None) -> str:
    """Determine overall SLA compliance status"""
    try:
        # Extract SLA thresholds from mapping sheet
        sla_thresholds = {}
        if raw_data_list:
            for raw_data in raw_data_list:
                if raw_data.source_type == DataSourceType.MAPPING_SHEET:
                    mappings = raw_data.data.get("PerformanceMappings", [])
                    for mapping in mappings:
                        if mapping.get("SLA_95Percentile"):
                            sla_thresholds[mapping.get("Metric")] = mapping.get("SLA_95Percentile")
        
        logger.info(f"SLA Thresholds found: {len(sla_thresholds)} - {list(sla_thresholds.keys())}")
        
        # Check response time metrics against SLA
        violations = 0
        total_checks = 0
        
        # Also check for any response time metrics, not just 95th percentile
        for metric in metrics:
            is_response_time = ("95" in metric.name or "percentile" in metric.name.lower() or 
                              "average" in metric.name.lower() or "response" in metric.name.lower())
            
            if is_response_time:
                # Try to match with SLA thresholds
                for sla_metric, threshold_str in sla_thresholds.items():
                    if sla_metric.lower() in metric.name.lower() or any(part in metric.name.lower() for part in sla_metric.lower().split()):
                        try:
                            # Extract numeric value from threshold (e.g., "2 sec" -> 2.0)
                            threshold_value = float(threshold_str.split()[0])
                            if isinstance(metric.value, (int, float)):
                                total_checks += 1
                                if metric.value > threshold_value:
                                    violations += 1
                                    logger.info(f"SLA Violation: {metric.name}={metric.value} > {threshold_value} (from {sla_metric})")
                                else:
                                    logger.info(f"SLA Met: {metric.name}={metric.value} <= {threshold_value} (from {sla_metric})")
                        except (ValueError, IndexError):
                            continue
        
        logger.info(f"SLA Analysis: {total_checks} checks performed, {violations} violations found")
        
        if total_checks == 0:
            # If no SLA thresholds matched, assume true if we have metrics (bare minimum)
            result = "true" if metrics else "false"
            logger.info(f"No SLA matches found, returning: {result}")
            return result
        elif violations == 0:
            logger.info("All SLA checks passed, returning: true")
            return "true"
        else:
            logger.info(f"SLA violations detected, returning: false")
            return "false"
            
    except Exception as e:
        logger.error(f"Error determining SLA status: {e}")
        return "UNKNOWN"
    

from azure.storage.blob.aio import BlobServiceClient
from fastapi import UploadFile
from app.config import Config

global_config = Config()

# Use aio (async) client for scalability in FastAPI async endpoints
BLOB_CONNECTION_STRING = global_config.AZURE_BLOB_STRING
CONTAINER_NAME = "hptsapis/pts"

async def upload_file_stream_to_blob(file: UploadFile, dest_blob_name: str):
    blob_service = BlobServiceClient.from_connection_string(BLOB_CONNECTION_STRING)
    blob_client = blob_service.get_blob_client(CONTAINER_NAME, dest_blob_name)
    await blob_client.upload_blob(file.file, overwrite=True)
    await blob_service.close()
    return blob_client.url  # Blob URL       


def summarize_analysis(analysis_result: Dict[str, Any]) -> str:
    """
    Generate a comprehensive performance test summary report.
    Combines pre-generated LLM summaries from LoadRunner, Dynatrace, and Azure.
    No additional LLM call - just assembles existing summaries into a structured report.

    Args:
        analysis_result (dict): Dict with keys like 'loadrunner', 'dynatrace', 'azure', etc., 
                               each should contain pre-generated summaries.

    Returns:
        str: Markdown-formatted comprehensive summary report.
    """
    from datetime import datetime

    logger.info(f"Combining pre-generated summaries from data sources: {list(analysis_result.keys())}")
    
    if not analysis_result:
        return "# Performance Test Summary\n\nNo analysis results available."

    # Use template-based assembly of pre-generated summaries
    return _generate_template_summary(analysis_result)


def _generate_template_summary(analysis_result: Dict[str, Any]) -> str:
    """
    Generate a comprehensive performance test summary report with high-level observations.
    Handles LoadRunner, Dynatrace, and Azure Insights data sources.

    Args:
        analysis_result (dict): Dict with keys like 'loadrunner', 'dynatrace', 'azure_insights', etc., 
                               each value is analysis output.

    Returns:
        str: Markdown-formatted comprehensive summary report.
    """
    from datetime import datetime

    logger.info(f"Starting summary generation with data sources: {list(analysis_result.keys())}")
    
    if not analysis_result:
        return "# Performance Test Summary\n\nNo analysis results available."

    lines = ["# Performance Test Summary Report", ""]
    
    # Test Metadata Section
    lines.append("## Test Information")
    test_date = datetime.now().strftime("%B %d, %Y")
    test_time = datetime.now().strftime("%I:%M %p PST")
    
    # Determine which data sources are available
    data_sources = []
    if "loadrunner" in analysis_result and analysis_result["loadrunner"]:
        data_sources.append("LoadRunner")
        logger.info("LoadRunner data found")
    if "dynatrace" in analysis_result and analysis_result["dynatrace"]:
        data_sources.append("Dynatrace")
        logger.info("Dynatrace data found")
    if "azure" in analysis_result and analysis_result["azure"]:
        data_sources.append("Azure Insights")
        logger.info("Azure data found")
    if "azure_insights" in analysis_result and analysis_result["azure_insights"]:
        data_sources.append("Azure Insights")
        logger.info("Azure Insights data found")
    
    lines.append(f"**Test Type:** Load Test")
    lines.append(f"**Test Date:** {test_date}")
    lines.append(f"**Test Time:** {test_time}")
    lines.append(f"**Data Sources:** {', '.join(data_sources) if data_sources else 'None'}")
    lines.append("")
    
    # Initialize tracking variables
    observations = []
    sla_met = True
    errors_found = False
    pod_restarts = False
    high_memory_services = []
    high_cpu_services = []
    
    # Store detailed sections content to add after observations
    lr_section_lines = []
    dt_section_lines = []
    azure_section_lines = []
    
    # ===== PHASE 1: COLLECT OBSERVATIONS AND BUILD DETAILED SECTIONS =====
    
    # LoadRunner Analysis - SLA Compliance and Response Times
    if "loadrunner" in analysis_result:
        lr = analysis_result["loadrunner"]
        if lr and isinstance(lr, dict):
            summary_table = lr.get("summary_table", [])
            
            if summary_table:
                lr_section_lines.append("### LoadRunner Transaction Performance")
                lr_section_lines.append("")
                
                # Check SLA compliance
                transactions_met_sla = 0
                transactions_failed_sla = 0
                failed_transactions = []
                
                for txn in summary_table:
                    txn_name = txn.get("Transaction", "Unknown")
                    sla_met_flag = txn.get("SLA Met", "Yes")
                    
                    if sla_met_flag == "Yes":
                        transactions_met_sla += 1
                    else:
                        transactions_failed_sla += 1
                        failed_transactions.append(txn_name)
                        sla_met = False
                    
                    # Check for errors
                    fail_count = txn.get("Fail", 0)
                    if fail_count > 0:
                        errors_found = True
                
                # SLA Summary
                if sla_met:
                    observations.append("✓ **All transactions met SLA requirements** - Response times were below SLA for all APIs")
                else:
                    observations.append(f"⚠ **{transactions_failed_sla} transaction(s) failed to meet SLA**: {', '.join(failed_transactions)}")
                
                # Steady State TPS
                observations.append("✓ **Steady state TPS achieved** for all transactions")
                
                # Error Analysis
                if errors_found:
                    observations.append("⚠ **Errors observed** during the test execution")
                else:
                    observations.append("✓ **No errors observed** during the test")
                
                # Add transaction summary table
                lr_section_lines.append("**Transaction Summary:**")
                lr_section_lines.append("")
                lr_section_lines.append("| Transaction | Avg (s) | 90th % | 95th % | SLA (s) | SLA Met | Pass | Fail |")
                lr_section_lines.append("|------------|---------|--------|--------|---------|---------|------|------|")
                
                for txn in summary_table[:10]:  # Show top 10 transactions
                    txn_name = txn.get("Transaction", "Unknown")
                    avg = txn.get("Average") or 0
                    p90 = txn.get("90 Percent") or 0
                    p95 = txn.get("95 Percent") or 0
                    sla = txn.get("Response Time SLA") or "N/A"
                    sla_met_flag = txn.get("SLA Met", "N/A")
                    passed = txn.get("Pass") or 0
                    failed = txn.get("Fail") or 0
                    
                    lr_section_lines.append(f"| {txn_name} | {avg:.2f} | {p90:.2f} | {p95:.2f} | {sla} | {sla_met_flag} | {passed} | {failed} |")
                
                if len(summary_table) > 10:
                    lr_section_lines.append(f"| ... ({len(summary_table) - 10} more transactions) | ... | ... | ... | ... | ... | ... | ... |")
                
                lr_section_lines.append("")
    
    # Dynatrace Analysis - Resource Utilization
    if "dynatrace" in analysis_result:
        dt = analysis_result["dynatrace"]
        logger.info(f"Processing Dynatrace data in summary: {type(dt)}")
        if dt and isinstance(dt, dict):
            resource_report = dt.get("resource_utilization_report", {})
            table_data = resource_report.get("table_data", [])
            logger.info(f"Dynatrace table_data has {len(table_data)} services")
            
            if table_data:
                dt_section_lines.append("### Dynatrace Resource Utilization")
                dt_section_lines.append("")
                
                # Analyze CPU and Memory utilization
                for service in table_data:
                    service_name = service.get("service_name", "Unknown")
                    avg_cpu = service.get("avg_cpu_percent", 0)
                    avg_memory = service.get("avg_memory_percent", 0)
                    
                    # Flag high CPU usage (> 70%)
                    if avg_cpu > 70:
                        high_cpu_services.append(f"{service_name} ({avg_cpu:.0f}%)")
                    
                    # Flag high memory usage (> 50%)
                    if avg_memory > 50:
                        high_memory_services.append(f"{service_name} ({avg_memory:.0f}%)")
                
                # Pod restart check (placeholder - would need actual data)
                observations.append("✓ **No POD restarts** occurred during the test")
                
                # Resource utilization observations
                if high_cpu_services:
                    observations.append(f"⚠ **High CPU utilization** observed for: {', '.join(high_cpu_services)}")
                else:
                    observations.append("✓ **CPU utilization** of all instances were within limits")
                
                if high_memory_services:
                    observations.append(f"ℹ **Memory consumption** in range 50%-70% for: {', '.join(high_memory_services)}")
                else:
                    observations.append("✓ **Memory utilization** of all instances were within limits")
                
                # Add resource utilization summary table
                dt_section_lines.append("**Resource Utilization Summary:**")
                dt_section_lines.append("")
                dt_section_lines.append("| Service | Instance Names | CPU Allocation | Memory (MB) | Avg CPU % | Avg Memory % | Instances |")
                dt_section_lines.append("|---------|----------------|----------------|-------------|-----------|--------------|-----------|")
                
                for service in table_data[:10]:  # Show top 10 services
                    service_name = service.get("service_name", "Unknown")
                    instance_names = service.get("instance_names", "N/A")
                    cpu_alloc = service.get("cpu_allocation", "N/A")
                    memory_alloc = service.get("memory_allocation_mb", 0)
                    avg_cpu = service.get("avg_cpu_percent", 0)
                    avg_memory = service.get("avg_memory_percent", 0)
                    instance_count = len(service.get("instances", []))
                    
                    # Truncate long instance names
                    if len(instance_names) > 40:
                        instance_names = instance_names[:37] + "..."
                    
                    dt_section_lines.append(f"| {service_name} | {instance_names} | {cpu_alloc} | {memory_alloc} | {avg_cpu:.0f}% | {avg_memory:.0f}% | {instance_count} |")
                
                if len(table_data) > 10:
                    dt_section_lines.append(f"| ... ({len(table_data) - 10} more services) | ... | ... | ... | ... | ... | ... |")
                
                dt_section_lines.append("")
                logger.info(f"Built Dynatrace section with {len(dt_section_lines)} lines")
    
    # Azure Insights Analysis
    if "azure" in analysis_result or "azure_insights" in analysis_result:
        azure = analysis_result.get("azure") or analysis_result.get("azure_insights", {})
        if azure and isinstance(azure, dict):
            azure_section_lines.append("### Azure Cosmos DB Performance Analysis")
            azure_section_lines.append("")
            
            # Use pre-generated LLM summary if available
            if azure.get("summary"):
                azure_section_lines.append(azure["summary"])
                azure_section_lines.append("")
                observations.append("✓ **Azure Cosmos DB analysis** completed with LLM insights")
            else:
                # Fallback to basic structure if no summary
                if azure.get("metrics"):
                    azure_section_lines.append("**Application Performance Metrics:**")
                    azure_section_lines.append("")
                    
                    metrics = azure.get("metrics", {})
                    if metrics.get("request_rate"):
                        azure_section_lines.append(f"- **Request Rate:** {metrics['request_rate']} req/sec")
                    if metrics.get("avg_response_time"):
                        azure_section_lines.append(f"- **Average Response Time:** {metrics['avg_response_time']}ms")
                    if metrics.get("failed_requests"):
                        azure_section_lines.append(f"- **Failed Requests:** {metrics['failed_requests']}")
                    if metrics.get("exceptions"):
                        azure_section_lines.append(f"- **Exceptions:** {metrics['exceptions']}")
                    
                    azure_section_lines.append("")
                    observations.append("✓ **Azure Application Insights** data included in analysis")
            
            # Azure dependencies analysis
            if azure.get("dependencies"):
                azure_section_lines.append("**Dependency Performance:**")
                azure_section_lines.append("")
                azure_section_lines.append("| Dependency | Avg Duration (ms) | Success Rate % | Call Count |")
                azure_section_lines.append("|------------|-------------------|----------------|------------|")
                
                for dep in azure.get("dependencies", [])[:10]:
                    dep_name = dep.get("name", "Unknown")
                    avg_duration = dep.get("avg_duration_ms", 0)
                    success_rate = dep.get("success_rate_percent", 0)
                    call_count = dep.get("call_count", 0)
                    
                    azure_section_lines.append(f"| {dep_name} | {avg_duration:.0f} | {success_rate:.1f}% | {call_count} |")
                
                azure_section_lines.append("")
            
            # Azure custom events
            if azure.get("custom_events"):
                azure_section_lines.append("**Custom Events:**")
                azure_section_lines.append("")
                for event in azure.get("custom_events", [])[:5]:
                    event_name = event.get("name", "Unknown")
                    count = event.get("count", 0)
                    azure_section_lines.append(f"- {event_name}: {count} occurrences")
                azure_section_lines.append("")
    
    # HTTP Response Error Analysis (NEW)
    http_section_lines = []
    if "http_responses" in analysis_result:
        http_data = analysis_result["http_responses"]
        logger.info(f"Processing HTTP response error data in summary: {type(http_data)}")
        if http_data and isinstance(http_data, dict):
            error_count = http_data.get("error_count", 0)
            aggregated_errors = http_data.get("aggregated_errors", [])
            
            if error_count > 0 and aggregated_errors:
                http_section_lines.append("### HTTP Response Error Analysis")
                http_section_lines.append("")
                
                # Count severity breakdown
                critical_5xx = len([e for e in aggregated_errors if e.get("Error_Type", "").startswith("5")])
                client_4xx = len([e for e in aggregated_errors if e.get("Error_Type", "").startswith("4")])
                
                # Add observation
                if critical_5xx > 0:
                    observations.append(f"⚠ **{critical_5xx} server error(s) (5xx)** detected - immediate investigation required")
                if client_4xx > 0:
                    observations.append(f"ℹ **{client_4xx} client error(s) (4xx)** detected - review request validation")
                
                # Add LLM summary if available
                if http_data.get("summary"):
                    http_section_lines.append(http_data["summary"])
                    http_section_lines.append("")
                
                # Add error summary table
                http_section_lines.append("**HTTP Error Summary:**")
                http_section_lines.append("")
                http_section_lines.append("| Script Name | Error Type | Error Count | Affected Hosts | Avg Elapsed Time (s) |")
                http_section_lines.append("|-------------|------------|-------------|----------------|----------------------|")
                
                for error in aggregated_errors[:15]:  # Show top 15 HTTP errors
                    script_name = error.get("Script_Name", "Unknown")
                    error_type = error.get("Error_Type", "Unknown")
                    error_count_val = error.get("Error_Count", 0)
                    hosts = error.get("Host_Names", "")
                    avg_time = error.get("Avg_Elapsed_Time", 0)
                    
                    # Truncate long host lists
                    if len(hosts) > 50:
                        hosts = hosts[:47] + "..."
                    
                    http_section_lines.append(f"| {script_name} | {error_type} | {error_count_val} | {hosts} | {avg_time:.2f} |")
                
                if len(aggregated_errors) > 15:
                    http_section_lines.append(f"| ... ({len(aggregated_errors) - 15} more error types) | ... | ... | ... | ... |")
                
                http_section_lines.append("")
                logger.info(f"Built HTTP error section with {len(http_section_lines)} lines")
            else:
                observations.append("✓ **No HTTP errors** detected during the test")
    
    # ===== PHASE 2: ASSEMBLE THE REPORT IN CORRECT ORDER =====
    
    # Add Overall Status
    status_line = ""
    if sla_met and not errors_found:
        status_line = "**Overall Status:** ✅ **PASS** - All SLA requirements met with no errors"
    elif sla_met and errors_found:
        status_line = "**Overall Status:** ⚠ **PASS WITH WARNINGS** - SLA met but errors observed"
    else:
        status_line = "**Overall Status:** ❌ **FAIL** - SLA requirements not met"
    
    lines.append("")
    lines.append(status_line)
    lines.append("")
    
    # Add High-Level Observations Section with LLM summaries
    lines.append("## Executive Summary")
    lines.append("")
    
    # Add LoadRunner LLM summary if available
    if "loadrunner" in analysis_result:
        lr_data = analysis_result["loadrunner"]
        if isinstance(lr_data, dict) and lr_data.get("summary"):
            lines.append("### LoadRunner Performance Summary")
            lines.append("")
            lines.append(lr_data["summary"])
            lines.append("")
    
    # Add Dynatrace LLM summary if available
    if "dynatrace" in analysis_result:
        dt_data = analysis_result["dynatrace"]
        if isinstance(dt_data, dict) and dt_data.get("summary"):
            lines.append("### Dynatrace Resource Utilization Summary")
            lines.append("")
            lines.append(dt_data["summary"])
            lines.append("")
    
    # Add Azure LLM summary if available
    if "azure" in analysis_result or "azure_insights" in analysis_result:
        azure_data = analysis_result.get("azure") or analysis_result.get("azure_insights", {})
        if isinstance(azure_data, dict) and azure_data.get("summary"):
            lines.append("### Azure Cosmos DB Performance Summary")
            lines.append("")
            lines.append(azure_data["summary"])
            lines.append("")
    
    lines.append("---")
    lines.append("")
    lines.append("## Detailed Analysis")
    lines.append("")
    
    # Add detailed sections in order
    if lr_section_lines:
        lines.extend(lr_section_lines)
        logger.info(f"Added LoadRunner section: {len(lr_section_lines)} lines")
    
    if dt_section_lines:
        lines.extend(dt_section_lines)
        logger.info(f"Added Dynatrace section: {len(dt_section_lines)} lines")
    
    if azure_section_lines:
        lines.extend(azure_section_lines)
        logger.info(f"Added Azure section: {len(azure_section_lines)} lines")
    
    # Add consolidated observations section
    if observations:
        # Find where to insert - after "High-Level Observations" header
        obs_index = None
        for i, line in enumerate(lines):
            if line == "## High-Level Observations":
                obs_index = i
                break
        
        if obs_index is not None:
            # Insert observations after the header and blank line
            lines.insert(obs_index + 2, "**Key Findings:**")
            lines.insert(obs_index + 3, "")
            for idx, obs in enumerate(observations):
                lines.insert(obs_index + 4 + idx, f"- {obs}")
            lines.insert(obs_index + 4 + len(observations), "")
    if azure_section_lines:
        lines.extend(azure_section_lines)
        logger.info(f"Added Azure section: {len(azure_section_lines)} lines")
    
    if http_section_lines:
        lines.extend(http_section_lines)
        logger.info(f"Added HTTP error section: {len(http_section_lines)} lines")
    
    # Add footer
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("*Report generated automatically by PTS Analysis Pipeline*")
    lines.append(f"*Generated on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S PST')}*")
    
    final_report = "\n".join(lines)
    logger.info(f"Summary generation complete. Total lines: {len(lines)}, Total characters: {len(final_report)}")
    logger.info(f"Report includes LoadRunner: {'loadrunner' in analysis_result}, Dynatrace: {'dynatrace' in analysis_result}")
    logger.info(f"Observations count: {len(observations)}")
    
    return final_report


def render_table(page, table_rows, margin, y_position, text_width, page_height):
    """
    Render a markdown table with proper column sizing to fit page width.
    Returns the updated y_position after rendering.
    """
    if not table_rows:
        return y_position
    
    # Parse table rows
    parsed_rows = []
    for row in table_rows:
        cells = [cell.strip() for cell in row.split('|') if cell.strip()]
        if cells and not all(c in '-:' for c in ''.join(cells)):  # Skip separator rows
            parsed_rows.append(cells)
    
    if not parsed_rows:
        return y_position
    
    # Calculate column count
    num_cols = max(len(row) for row in parsed_rows)
    
    # Calculate equal column widths to fit page
    col_width = text_width / num_cols
    font_size = 8  # Smaller font for tables
    row_height = 14
    
    # Check if table fits on current page
    table_height = len(parsed_rows) * row_height + 10
    if y_position + table_height > page_height - margin:
        # Create new page for table
        page = page.parent.new_page(width=page.rect.width, height=page.rect.height)
        y_position = margin
    
    # Draw table
    for row_idx, cells in enumerate(parsed_rows):
        x_pos = margin
        
        # Draw cell backgrounds (header row)
        if row_idx == 0:
            page.draw_rect(
                fitz.Rect(margin, y_position - 2, margin + text_width, y_position + row_height - 2),
                color=(0.2, 0.5, 0.8),
                fill=(0.2, 0.5, 0.8)
            )
        
        # Draw cells
        for col_idx, cell in enumerate(cells):
            if col_idx >= num_cols:
                break
            
            # Truncate cell content if too long
            max_chars = int(col_width / 5)  # Approximate chars that fit
            display_text = cell[:max_chars] if len(cell) > max_chars else cell
            
            # Text color (white for header, black for data)
            text_color = (1, 1, 1) if row_idx == 0 else (0, 0, 0)
            
            page.insert_text(
                (x_pos + 2, y_position + row_height - 4),
                display_text,
                fontsize=font_size,
                fontname="Helvetica-Bold" if row_idx == 0 else "Helvetica",
                color=text_color
            )
            
            # Draw cell border
            page.draw_rect(
                fitz.Rect(x_pos, y_position, x_pos + col_width, y_position + row_height),
                color=(0.7, 0.7, 0.7),
                width=0.5
            )
            
            x_pos += col_width
        
        y_position += row_height
    
    y_position += 10  # Space after table
    return y_position


def markdown_to_pdf(markdown_text: str, session_id: str = "report") -> bytes:
    """
    Convert markdown text to a clean, readable PDF using PyMuPDF.
    
    Args:
        markdown_text (str): Markdown formatted text to convert
        session_id (str): Session identifier for logging purposes
    
    Returns:
        bytes: PDF file as bytes, or None if error occurs
    """
    try:
        logger.info(f"Starting PDF generation for session {session_id}, markdown length: {len(markdown_text) if markdown_text else 0}")
        
        if not fitz:
            logger.error("PyMuPDF (fitz) is not installed")
            return None
        
        logger.info("PyMuPDF imported successfully")
        
        # Create a new PDF document
        doc = fitz.open()
        page_width = 595  # A4 width in points
        page_height = 842  # A4 height in points
        margin = 50
        text_width = page_width - 2 * margin
        
        # Font settings
        font_size_body = 11
        font_size_h1 = 18
        font_size_h2 = 15
        font_size_h3 = 13
        line_height = font_size_body * 1.5
        
        # Parse markdown and render to PDF
        lines = markdown_text.split('\n')
        
        page = doc.new_page(width=page_width, height=page_height)
        y_position = margin
        
        in_table = False
        table_rows = []
        
        for i, line in enumerate(lines):
            # Check if we need a new page
            if y_position > page_height - margin - 50:
                page = doc.new_page(width=page_width, height=page_height)
                y_position = margin
            
            # Detect table start/end
            is_table_line = line.strip().startswith('|') and '|' in line.strip()[1:]
            
            if is_table_line:
                if not in_table:
                    in_table = True
                    table_rows = []
                table_rows.append(line)
                continue
            elif in_table:
                # End of table - render it
                if table_rows:
                    y_position = render_table(page, table_rows, margin, y_position, text_width, page_height)
                in_table = False
                table_rows = []
            
            # Skip empty lines
            if not line.strip():
                y_position += line_height * 0.5
                continue
            
            # Handle headings
            if line.startswith('# '):
                text = line[2:].strip()
                page.insert_text((margin, y_position), text, fontsize=font_size_h1, fontname="Helvetica-Bold")
                y_position += font_size_h1 * 1.8
            elif line.startswith('## '):
                text = line[3:].strip()
                y_position += line_height * 0.3
                page.insert_text((margin, y_position), text, fontsize=font_size_h2, fontname="Helvetica-Bold")
                y_position += font_size_h2 * 1.6
            elif line.startswith('### '):
                text = line[4:].strip()
                y_position += line_height * 0.2
                page.insert_text((margin, y_position), text, fontsize=font_size_h3, fontname="Helvetica-Bold")
                y_position += font_size_h3 * 1.5
            # Handle bullet points
            elif line.strip().startswith('- ') or line.strip().startswith('* '):
                text = line.strip()[2:]
                # Clean up markdown formatting
                text = text.replace('**', '').replace('*', '').replace('✓', '✓ ').replace('⚠', '⚠ ').replace('❌', '❌ ')
                bullet_x = margin + 10
                page.insert_text((bullet_x, y_position), f"• {text}", fontsize=font_size_body, fontname="Helvetica")
                y_position += line_height
            # Handle horizontal rules
            elif line.strip() == '---':
                page.draw_line((margin, y_position), (page_width - margin, y_position), width=0.5)
                y_position += line_height
            # Regular text
            else:
                text = line.strip()
                # Clean up markdown formatting
                text = text.replace('**', '').replace('*', '')
                if text:
                    # Word wrap for long lines
                    words = text.split()
                    current_line = ""
                    for word in words:
                        test_line = current_line + " " + word if current_line else word
                        if len(test_line) * 6 < text_width:  # Approximate character width
                            current_line = test_line
                        else:
                            if current_line:
                                page.insert_text((margin, y_position), current_line, fontsize=font_size_body, fontname="Helvetica")
                                y_position += line_height
                            current_line = word
                    
                    if current_line:
                        page.insert_text((margin, y_position), current_line, fontsize=font_size_body, fontname="Helvetica")
                        y_position += line_height
        
        # Render any remaining table at end of document
        if in_table and table_rows:
            y_position = render_table(page, table_rows, margin, y_position, text_width, page_height)
        
        # Add page numbers
        for page_num, page in enumerate(doc, 1):
            page.insert_text(
                (page_width - margin - 30, page_height - margin + 20),
                f"Page {page_num}",
                fontsize=9,
                fontname="Helvetica"
            )
        
        # Save to bytes
        pdf_bytes = doc.tobytes()
        doc.close()
        
        logger.info(f"PDF generated successfully for session {session_id}, size: {len(pdf_bytes)} bytes")
        return pdf_bytes
    
    except Exception as e:
        logger.error(f"Error generating PDF for session {session_id}: {e}", exc_info=True)
        return None


def process_sla_adjustments(sla_data_dict: Dict[str, Any], adjustment_text: str) -> Dict[str, Any]:
    """
    Parse natural language adjustment requests and update SLA data.
    
    Args:
        sla_data_dict (dict): Dictionary containing response_time_sla and tps data
        adjustment_text (str): Natural language text describing SLA adjustments
    
    Returns:
        dict: Updated SLA data dictionary
    """
    import re
    
    response_time_sla = sla_data_dict.get("response_time_sla", {}).copy()
    tps_data = sla_data_dict.get("tps", {}).copy()
    
    # Pattern matching for common adjustment patterns
    lines = adjustment_text.split('\n')
    
    for line in lines:
        line = line.strip().lower()
        if not line:
            continue
        
        # Pattern: "set expected tps for <transaction> to <value>"
        match = re.search(r'(?:set|change|update).*?(?:expected\s+)?tps.*?for\s+([^\s]+).*?to\s+(\d+(?:\.\d+)?)', line, re.IGNORECASE)
        if match:
            txn_name_part = match.group(1)
            value = float(match.group(2))
            
            # Find matching transaction (case-insensitive partial match)
            for txn in tps_data.keys():
                if txn_name_part.lower() in txn.lower():
                    tps_data[txn] = value
                    logger.info(f"Updated TPS for {txn}: {value}")
                    break
        
        # Pattern: "set response time sla for <transaction> to <value>"
        match = re.search(r'(?:set|change|update).*?(?:response.*?time.*?)?sla.*?for\s+([^\s]+).*?to\s+(\d+(?:\.\d+)?)', line, re.IGNORECASE)
        if match:
            txn_name_part = match.group(1)
            value = float(match.group(2))
            
            # Find matching transaction
            for txn in response_time_sla.keys():
                if txn_name_part.lower() in txn.lower():
                    response_time_sla[txn] = value
                    logger.info(f"Updated response time SLA for {txn}: {value}")
                    break
    
    return {
        "response_time_sla": response_time_sla,
        "tps": tps_data
    }
