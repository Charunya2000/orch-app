import re
import time

from concurrent.futures import (
    ThreadPoolExecutor,
    as_completed,
)
from typing import Any, Callable

from app.cmat.qa_repository import (
    MAX_REVIEW_ATTEMPTS,
    claim_job,
    finish_job,
    mark_job_error,
    mark_question_error,
    mark_question_processing,
    save_question_review,
)


MAX_CONCURRENT_REVIEWS = 3

RETRY_DELAYS_SECONDS = [
    2,
    5,
    10,
]


def combine_response_text(
    item: dict[str, Any],
) -> str:
    values = []

    for response in item.get(
        "responses",
        [],
    ):
        if not isinstance(
            response,
            dict,
        ):
            continue

        value = str(
            response.get("value")
            or ""
        ).strip()

        if value:
            values.append(value)

    return "\n\n".join(values)


def extract_suggested_revision(
    review_text: str,
) -> str:
    match = re.search(
        r"(?:^|\n)\s*"
        r"(?:#+\s*)?"
        r"5[\.\)]\s*"
        r"\*\*Suggested revision\*\*"
        r"\s*:?\s*"
        r"(.*?)"
        r"(?="
        r"\n\s*(?:#+\s*)?"
        r"6[\.\)]\s*"
        r"\*\*Final action\*\*"
        r"|\Z"
        r")",
        review_text or "",
        flags=(
            re.IGNORECASE
            | re.DOTALL
        ),
    )

    return (
        match.group(1).strip()
        if match
        else ""
    )


def process_one_question(
    document_id: str,
    nuid: str,
    item: dict[str, Any],
    review_callable: Callable[
        [dict[str, Any]],
        str,
    ],
    provider: str,
) -> dict[str, Any]:
    question_number = str(
        item.get("questionNumber")
        or ""
    )

    if (
        item.get("reviewStatus")
        == "completed"
    ):
        return {
            "questionNumber":
                question_number,
            "status":
                "skipped",
        }

    attempts_used = int(
        item.get("reviewAttempts")
        or 0
    )

    response_text = combine_response_text(
        item
    )

    last_error = None

    while (
        attempts_used
        < MAX_REVIEW_ATTEMPTS
    ):
        claimed = mark_question_processing(
            document_id,
            question_number,
            nuid,
        )

        if not claimed:
            return {
                "questionNumber":
                    question_number,
                "status":
                    "not-claimed",
            }

        attempts_used += 1

        try:
            review_text = review_callable(
                {
                    "question": str(
                        item.get(
                            "question"
                        )
                        or ""
                    ),
                    "qaReview":
                        response_text,
                    "rawText":
                        "",
                    "provider":
                        provider,
                }
            )

            save_question_review(
                document_id,
                question_number,
                nuid,
                review_text,
                response_text,
                extract_suggested_revision(
                    review_text
                ),
            )

            return {
                "questionNumber":
                    question_number,
                "status":
                    "completed",
            }

        except Exception as exc:
            last_error = exc

            mark_question_error(
                document_id,
                question_number,
                str(exc),
                nuid,
            )

            if (
                attempts_used
                < MAX_REVIEW_ATTEMPTS
            ):
                delay_index = min(
                    attempts_used - 1,
                    len(
                        RETRY_DELAYS_SECONDS
                    ) - 1,
                )

                time.sleep(
                    RETRY_DELAYS_SECONDS[
                        delay_index
                    ]
                )

    return {
        "questionNumber":
            question_number,
        "status":
            "error",
        "error":
            str(last_error),
    }

def process_qa_job(
    document_id: str,
    nuid: str,
    review_callable: Callable[
        [dict[str, Any]],
        str,
    ],
    provider: str = "gpt",
) -> dict[str, Any]:
    print(
        "[CMAT QA BATCH] Starting:",
        {
            "documentId": document_id,
            "nuid": nuid,
            "provider": provider,
        },
    )

    job = claim_job(
        document_id,
        nuid,
    )

    if job is None:
        print(
            "[CMAT QA BATCH] Job not claimed:",
            {
                "documentId": document_id,
                "nuid": nuid,
            },
        )

        return {
            "ok": False,
            "documentId": document_id,
            "message": (
                "Job is completed, already processing, "
                "or does not exist."
            ),
        }

    print(
        "[CMAT QA BATCH] Claimed:",
        {
            "documentId": document_id,
            "status": job.get("status"),
            "questionCount": len(
                job.get(
                    "rawResponse",
                    [],
                )
            ),
        },
    )

    items_to_process = [
        item
        for item in job.get(
            "rawResponse",
            [],
        )
        if (
            isinstance(item, dict)
            and item.get("reviewStatus")
            != "completed"
            and int(
                item.get("reviewAttempts")
                or 0
            )
            < MAX_REVIEW_ATTEMPTS
        )
    ]

    print(
        "[CMAT QA BATCH] Selected:",
        {
            "documentId": document_id,
            "questionCount": len(
                items_to_process
            ),
        },
    )

    try:
        results = []

        with ThreadPoolExecutor(
            max_workers=MAX_CONCURRENT_REVIEWS
        ) as executor:
            futures = [
                executor.submit(
                    process_one_question,
                    document_id,
                    nuid,
                    item,
                    review_callable,
                    provider,
                )
                for item in items_to_process
            ]

            for future in as_completed(
                futures
            ):
                result = future.result()
                results.append(result)

                print(
                    "[CMAT QA BATCH]",
                    document_id,
                    result,
                )

        final_job = finish_job(
            document_id,
            nuid,
        )

        final_result = {
            "ok": (
                final_job.get("status")
                == "completed"
            ),
            "documentId": document_id,
            "status": final_job.get(
                "status"
            ),
            "processedQuestionCount":
                final_job.get(
                    "processedQuestionCount",
                    0,
                ),
            "failedQuestionCount":
                final_job.get(
                    "failedQuestionCount",
                    0,
                ),
            "totalQuestionCount":
                final_job.get(
                    "totalQuestionCount",
                    0,
                ),
            "processingError":
                final_job.get(
                    "processingError"
                ),
            "results": results,
        }

        print(
            "[CMAT QA BATCH] Finished:",
            final_result,
        )

        return final_result

    except Exception as exc:
        print(
            "[CMAT QA BATCH] Job failed:",
            {
                "documentId": document_id,
                "error": str(exc),
            },
        )

        mark_job_error(
            document_id,
            str(exc),
            nuid,
        )

        raise