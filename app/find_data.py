from pathlib import Path
from typing import Literal
from pydantic import BaseModel
from pydantic_ai import Agent, RunContext, BinaryContent
import urllib.request
import base64
import json
import mimetypes
from typing import Optional
from pydantic_ai.models.google import GoogleModel, GoogleModelSettings
from pydantic_ai.providers.google import GoogleProvider

from app.common import WORK_DIR, get_cfg, human_sleep, terminal_hyperlink, DEBUG
import uuid

# --------------------------------------------------------------------------------

class AgentDeps(BaseModel):
    """
    Dependency definition for the agent.
    """
    url: str
    price: str
    title: str
    description: str
    img_urls: list[str]
    query: str

class AgentOutput(BaseModel):
    """
    Output definition for the agent.
    """
    price: float
    num_pills: int
    pills_per_serving: int
    weight_per_serving: float
    weight_unit: Literal["g", "mg", "µg", "mcg", "ug"]
    # Flag the agent can set to indicate it needed images to do the extraction.
    # This is optional so older agents or prompts that don't set it still work.
    used_images: Optional[bool] = False

WEIGHT_UNIT_FACTORS = {
    "g": 1,
    "mg": 1e-3,
    "µg": 1e-6,
    "mcg": 1e-6,
    "ug": 1e-6,
}

# --------------------------------------------------------------------------------

agent = Agent(
    model=GoogleModel(
        'gemini-2.5-flash',
        provider=GoogleProvider(api_key=get_cfg("google_api_key")),
        settings=GoogleModelSettings(
            temperature=0.0,
        )
    ),
    deps_type=AgentDeps,
    output_type=AgentOutput
)


@agent.system_prompt
def system_prompt(ctx: RunContext[AgentDeps]) -> str:
    return f"""You are a module that extracts information from product listings. 
Your task is to find the following information:
- price (as a float in EUR)
- number of pills in the package (as an integer)
- number of pills per serving (as an integer)
- weight per serving (as a float)
- weight unit (as one of: g, mg, µg, mcg, ug)

You must pay close attention so as to not be tricked by misleading information. If no serving information is given at all, we assume one pill to be a serving.
However, often the weight is given per daily dose and what constitutes a daily dose is only specified in a hidden place in the description or in one of the images.
You must see through the noise and find the correct information. If key words like "daily dose", "tagesdosis", "portion", "serving" are mentioned anywhere in the description or title, you must make sure what the daily dose is. If you're unsure and don't have images to base your judgement on, it makes sense to escalate this to the image fallback by throwing an error.

NOTE: You may encounter combination supplements that contain multiple active ingredients. Ensure you extract the weight for the ingredient that matches the query: "{ctx.deps.query}".
NOTE: If the weight per pill is given as well as the number of pills per serving, prefer to use the weight per pill while setting pills per serving to 1.
NOTE: Sometimes you may encounter a supplement in powder form. In that case, set pills_per_serving and num_pills to 1, and weight_per_serving to the weight of the *entire* package (IGNORE serving information in this case).
"""

# --------------------------------------------------------------------------------

# Helper: download images and wrap as BinaryContent objects
def _download_images(urls: list[str], full_images: bool = False) -> list:
    """
    Download images and return a list that can be appended to the agent prompt.

    When full_images is True we return BinaryContent objects (so the agent
    receives the raw image). When full_images is False we attempt to run
    OCR on the image using Google Vision (if an API key is configured) and
    append the extracted text instead. If OCR is unavailable or fails we
    fall back to appending BinaryContent like before.
    """
    binaries: list = []
    g_api_key = None
    try:
        g_api_key = get_cfg('google_api_key')
    except Exception:
        g_api_key = None

    for idx, url in enumerate(urls):
        human_sleep()
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                data = resp.read()
                # try to get mime type from response headers, fallback to guess
                mime = resp.headers.get_content_type() if hasattr(resp, 'headers') else None
                if not mime or mime == 'application/octet-stream':
                    mime, _ = mimetypes.guess_type(url)
                if not mime:
                    mime = 'application/octet-stream'
                # filename fallback
                filename = url.split('/')[-1].split('?')[0] or 'image'

                # If debug is enabled in config, save the raw image to WORK_DIR
                try:
                    if DEBUG:
                        dest_dir = WORK_DIR
                        dest_dir.mkdir(parents=True, exist_ok=True)
                        unique_name = f"{uuid.uuid4().hex}_{idx}_{filename}"
                        dest_path = dest_dir / unique_name
                        try:
                            dest_path.write_bytes(data)
                        except Exception:
                            # If writing fails for some reason, continue without blocking
                            pass
                except Exception:
                    # non-fatal if get_cfg or path operations fail
                    pass

                # If the caller asked for full images, return BinaryContent as before
                if full_images or not g_api_key:
                    try:
                        binaries.append(BinaryContent(content=data, mime_type=mime, filename=filename))
                    except TypeError:
                        # fallback if BinaryContent expects different kw names
                        binaries.append(BinaryContent(data))
                    continue

                # Otherwise, try to OCR the image using Google Vision REST API
                try:
                    if DEBUG:
                        print(f"Attempting OCR on image {url} using Google Vision API...")
                    encoded = base64.b64encode(data).decode('ascii')
                    request_body = {
                        "requests": [
                            {
                                "image": {"content": encoded},
                                "features": [{"type": "DOCUMENT_TEXT_DETECTION"}],
                            }
                        ]
                    }
                    url_api = f"https://vision.googleapis.com/v1/images:annotate?key={g_api_key}"
                    req = urllib.request.Request(url_api, data=json.dumps(request_body).encode('utf-8'),
                                                 headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=15) as ocr_resp:
                        if DEBUG:
                            print(f"OCR request sent, reading response...")
                        resp_text = ocr_resp.read().decode('utf-8')
                        parsed = json.loads(resp_text)
                        # Try to get the full text (recommended) then fall back
                        text = None
                        try:
                            text = parsed['responses'][0].get('fullTextAnnotation', {}).get('text')
                        except Exception:
                            text = None
                        if not text:
                            try:
                                anns = parsed['responses'][0].get('textAnnotations', [])
                                if anns:
                                    text = anns[0].get('description')
                            except Exception:
                                print("Failed to get textAnnotations from OCR response")
                                print(parsed)
                                text = None

                        if text:
                            # prepend a small hint so the agent knows this came from OCR
                            ocr_text = f"<image_ocr>{filename}]\n" + text + "\n</image_ocr>\n"
                            if DEBUG:
                                print(f"\n{ocr_text}\n")
                            binaries.append(ocr_text)
                            continue
                except Exception as e:
                    # If OCR failed for any reason, fall back to sending the binary
                    print(f"OCR failed: {e}")
                    pass

                # fallback: append BinaryContent (same as original behavior)
                try:
                    binaries.append(BinaryContent(content=data, mime_type=mime, filename=filename))
                except TypeError:
                    binaries.append(BinaryContent(data))
        except Exception:
            # skip images that can't be fetched
            continue
    return binaries


def find_data(raw_data: AgentDeps, stage: int = 1) -> float:
    """
    Given raw product data, use the agent to extract structured information
    and compute the price per gram.
    """
    # First try: ask the agent to extract using text only
    user_prompt = f"""<title>
{raw_data.title}
</title>
<description>
{raw_data.description}
</description>
<price>
{raw_data.price}
</price>
"""

    need_images = False
    if stage < 2:
        try:
            response: AgentOutput = agent.run_sync(
                user_prompt=user_prompt,
                deps=raw_data,
                max_retries=2,
            ).output
        except Exception:
            # If the agent call fails (likely insufficient information), we'll try again with images
            need_images = True
            response = None

        # If the agent returned something but values look invalid, ask again with images
        if not need_images and response is not None:
            try:
                if (
                    response.num_pills <= 0
                    or response.pills_per_serving <= 0
                    or response.weight_per_serving <= 0
                ):
                    need_images = True
            except Exception:
                # If any unexpected shape occurs, request images
                need_images = True
    else:
        response = None
        need_images = True

    if need_images:
        if stage < 3:
            if stage < 2:
                print("Initial extraction insufficient, downloading images and retrying with OCR...")

            binaries = _download_images(raw_data.img_urls, False)
            # If we managed to fetch at least one image, call the agent again including them
            if binaries:
                response: AgentOutput = agent.run_sync(
                    user_prompt=[user_prompt] + binaries,
                    deps=raw_data,
                ).output
        else:
            binaries = None
            
        if not binaries or response is None:
            if stage < 3:
                print("OCR extraction insufficient, downloading images and retrying with full images...")

            binaries = _download_images(raw_data.img_urls, True)
            # If we managed to fetch at least one image, call the agent again including them
            if binaries:
                response: AgentOutput = agent.run_sync(
                    user_prompt=[user_prompt] + binaries,
                    deps=raw_data,
                ).output
            else:
                # No images available; propagate last good response if present, else raise
                if response is None:
                    raise RuntimeError("Could not extract data from text and no images could be downloaded")

    # Basic sanity checks on the final response
    if response is None:
        raise RuntimeError("Agent did not return a response")

    # Detailed validation with explicit error messages so it's clear which value failed
    if response.num_pills <= 0:
        raise ValueError(f"Invalid extraction: num_pills={response.num_pills} (must be > 0) for url={raw_data.url}")

    if response.pills_per_serving <= 0:
        raise ValueError(f"Invalid extraction: pills_per_serving={response.pills_per_serving} (must be > 0) for url={raw_data.url}")

    if response.weight_per_serving <= 0:
        raise ValueError(f"Invalid extraction: weight_per_serving={response.weight_per_serving} (must be > 0) for url={raw_data.url}")

    # returns price per gram
    if DEBUG:
        print(f"Extracted for {terminal_hyperlink(raw_data.title, raw_data.url)}: price={response.price}, num_pills={response.num_pills}, "
              f"pills_per_serving={response.pills_per_serving}, weight_per_serving={response.weight_per_serving}{response.weight_unit}")
    return response.price / (response.num_pills / response.pills_per_serving * response.weight_per_serving * WEIGHT_UNIT_FACTORS[response.weight_unit])

