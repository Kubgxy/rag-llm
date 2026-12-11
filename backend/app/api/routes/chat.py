from fastapi import APIRouter, HTTPException, Request
import asyncio
import re
from datetime import datetime
from app.schemas import ChatRequest, ChatResponse, ChatTitleRequest, CompareRequest, CompareResponse
from app.services import llm_service, runtime_manager



router = APIRouter(prefix="/chat", tags=["Chat"])


@router.post("/single", response_model=ChatResponse)
async def chat_single(request: ChatRequest, http_request: Request):
    """
    ถามคำถามกับ LLM โดยใช้ context จาก Vector Store

    Args:
        request: ChatRequest ที่มี query, model_name, session_id

    Returns:
        ChatResponse พร้อมคำตอบจาก LLM (อาจมี thinking blocks)
    """
    # ลงทะเบียน request สำหรับ tracking
    request_id = runtime_manager.register_request()
    
    try:
        print(f"💬 [API] ได้รับคำถาม: {request.query}")
        print(f"   Session: {request.session_id}, Model: {request.model_name}, RequestID: {request_id[:8]}")

        # ตรวจสอบว่า client ยังเชื่อมต่ออยู่หรือไม่
        if await http_request.is_disconnected():
            print(f"⚠️ [Chat] Client disconnected before processing (RequestID: {request_id[:8]})")
            raise HTTPException(status_code=499, detail="Client closed request")

        # ถามคำถาม (returns dict with thinking & answer)
        result = await llm_service.query_with_context(
            query=request.query,
            session_id=request.session_id,
            model_name=request.model_name
        )

        return ChatResponse(
            query=request.query,
            thinking=result.get("thinking"),
            answer=result.get("answer"),
            model_name=request.model_name,
            citations=result.get("citations")
        )

    except asyncio.CancelledError:
        print(f"⚠️ [Chat] Request cancelled (RequestID: {request_id[:8]})")
        raise HTTPException(status_code=499, detail="Request cancelled")
    except Exception as e:
        print(f"❌ [Chat Error] {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"เกิดข้อผิดพลาดในการตอบคำถาม: {str(e)}"
        )
    finally:
        # ยกเลิกการลงทะเบียน request
        runtime_manager.unregister_request(request_id)
        print(f"✅ [Chat] Request completed (RequestID: {request_id[:8]})")


@router.post("/suggest-title")
async def suggest_title(request: ChatTitleRequest):
    """
    สร้างชื่อแชทที่กระชับจากประโยคแรกของผู้ใช้

    Args:
        request: ChatTitleRequest ที่มี query และ optional model_name

    Returns:
        JSON with 'title' key (max 30 chars)
    """
    try:
        print(f"📝 [API] กำลังสร้างชื่อแชทจาก: {request.query[:50]}...")

        # สร้าง prompt เพื่อให้ LLM generalize
        title_prompt = (
            f"ให้สร้างชื่อเรื่องที่กระชับ 1-3 คำ ภาษาไทยเท่านั้น สำหรับคำถาม/หัวข้อต่อนี้:\n"
            f"\"{request.query}\"\n"
            f"ตอบเพียงชื่อเรื่องเท่านั้น ไม่มีตัวเลข ไม่มีคำอธิบาย:"
        )

        # ใช้ LLM ที่ specified หรือค่าเริ่มต้น
        model_name = request.model_name or "typhoon-2.5"
        llm = llm_service.get_llm(model_name)

        # Generate title (ไม่ใช้ session - แค่ plain generation)
        llm = llm_service.get_llm(model_name)

        # Use complete method (synchronous wrapped in thread)
        response = await asyncio.to_thread(
            llm.complete,
            title_prompt
        )

        title_text = str(response).strip()
        # Clean up: remove think tags, newlines, extra spaces, and take first 25 chars
        title_text = re.sub(r'<think>.*?</think>', '', title_text, flags=re.DOTALL).strip()
        title_text = ' '.join(title_text.split())[:25].strip()
        print(f"✅ [Title] สร้างชื่อสำเร็จ: {title_text}")

        return {"title": title_text}

    except Exception as e:
        print(f"❌ [Title Error] {str(e)}")
        # Return fallback title
        fallback_title = request.query[:30].strip()
        return {"title": fallback_title}


@router.put("/session/{session_id}/title")
async def update_session_title(session_id: str, request_data: dict):
    """
    บันทึกหรืออัปเดตชื่อเรื่องของห้องแชทใน PostgreSQL

    Args:
        session_id: Session ID
        request_data: dict ที่มี key 'title'
    """
    title = request_data.get("title")
    if not title:
        raise HTTPException(status_code=400, detail="กรุณาระบุชื่อเรื่อง (title)")

    from app.services.database import engine
    from app.models.db_models import ChatSession
    from sqlmodel import Session as SQLSession

    try:
        with SQLSession(engine) as db_session:
            session_obj = db_session.get(ChatSession, session_id)
            if not session_obj:
                session_obj = ChatSession(id=session_id, title=title)
            else:
                session_obj.title = title
                session_obj.updated_at = datetime.utcnow()
            
            db_session.add(session_obj)
            db_session.commit()
            print(f"📝 [Database] อัปเดตหัวข้อเซสชัน {session_id} เป็น: '{title}'")
            
        return {"status": "success", "session_id": session_id, "title": title}
    except Exception as e:
        print(f"❌ [Database Error] ไม่สามารถอัปเดตชื่อเซสชันได้: {str(e)}")
        raise HTTPException(status_code=500, detail=f"เกิดข้อผิดพลาด: {str(e)}")



@router.post("/compare", response_model=CompareResponse)
async def chat_compare(request: CompareRequest, http_request: Request):
    """
    ถามคำถามเดียวกันกับ 2 โมเดลแล้วเปรียบเทียบ

    Args:
        request: CompareRequest ที่มี query, model_a, model_b, session_id

    Returns:
        CompareResponse พร้อมคำตอบจากทั้ง 2 โมเดล
    """
    # ลงทะเบียน request สำหรับ tracking
    request_id = runtime_manager.register_request()
    
    try:
        if request.model_a == request.model_b:
            raise ValueError("โปรดเลือกโมเดลที่ต่างกัน")

        print(f"⚔️  [Compare] ถามทั้ง {request.model_a} และ {request.model_b}")
        print(f"   Query: {request.query}, RequestID: {request_id[:8]}")

        # ตรวจสอบว่า client ยังเชื่อมต่ออยู่หรือไม่
        if await http_request.is_disconnected():
            print(f"⚠️ [Compare] Client disconnected before processing")
            raise HTTPException(status_code=499, detail="Client closed request")

        # Query ทั้ง 2 โมเดลพร้อมกัน
        result_a, result_b = await asyncio.gather(
            llm_service.query_with_context(
                query=request.query,
                session_id=request.session_id,
                model_name=request.model_a
            ),
            llm_service.query_with_context(
                query=request.query,
                session_id=request.session_id,
                model_name=request.model_b
            )
        )

        print(f"📊 [Result A] answer length: {len(result_a.get('answer', ''))}, content: '{result_a.get('answer', '')[:50]}'...")
        print(f"📊 [Result B] answer length: {len(result_b.get('answer', ''))}, content: '{result_b.get('answer', '')[:50]}'...")

        return CompareResponse(
            query=request.query,
            response_a=ChatResponse(
                query=request.query,
                thinking=result_a.get("thinking"),
                answer=result_a.get("answer"),
                model_name=request.model_a,
                citations=result_a.get("citations")
            ),
            response_b=ChatResponse(
                query=request.query,
                thinking=result_b.get("thinking"),
                answer=result_b.get("answer"),
                model_name=request.model_b,
                citations=result_b.get("citations")
            )
        )

    except asyncio.CancelledError:
        print(f"⚠️ [Compare] Request cancelled (RequestID: {request_id[:8]})")
        raise HTTPException(status_code=499, detail="Request cancelled")
    except ValueError as e:
        print(f"⚠️  [Compare Error] {str(e)}")
        raise HTTPException(
            status_code=400,
            detail=str(e)
        )
    except Exception as e:
        print(f"❌ [Compare Error] {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"เกิดข้อผิดพลาดในการเปรียบเทียบ: {str(e)}"
        )
    finally:
        runtime_manager.unregister_request(request_id)
        print(f"✅ [Compare] Request completed (RequestID: {request_id[:8]})")
