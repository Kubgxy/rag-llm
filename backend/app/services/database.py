import sqlalchemy as sa
from sqlmodel import SQLModel, create_engine, Session
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from app.config import settings

# 1. Sync Database Configuration (used by LlamaIndex and setup)
engine = create_engine(
    settings.DATABASE_URL, 
    pool_pre_ping=True,  # ป้องกัน connection drops
    echo=False
)

# 2. Async Database Configuration (used by FastAPI routes)
async_engine = create_async_engine(
    settings.ASYNC_DATABASE_URL,
    pool_pre_ping=True,
    echo=False
)

async_session_maker = sessionmaker(
    async_engine, 
    class_=AsyncSession, 
    expire_on_commit=False
)

# FastAPI dependency to yield async session
async def get_db():
    async with async_session_maker() as session:
        try:
            yield session
        finally:
            await session.close()

# Synchronous session getter helper
def get_sync_db():
    with Session(engine) as session:
        try:
            yield session
        finally:
            session.close()

# Database Initializer (runs at FastAPI startup)
def init_db():
    print("🔄 [Database] กำลังเตรียมเชื่อมต่อ PostgreSQL...")
    try:
        # 0. ตรวจสอบและสร้างฐานข้อมูล 'rag_llm' หากยังไม่มีในระบบหลัก
        postgres_url = f"postgresql://{settings.POSTGRES_USER}:{settings.POSTGRES_PASSWORD}@{settings.POSTGRES_HOST}:{settings.POSTGRES_PORT}/postgres"
        temp_engine = sa.create_engine(postgres_url, isolation_level="AUTOCOMMIT")
        try:
            with temp_engine.connect() as conn:
                res = conn.execute(sa.text(f"SELECT 1 FROM pg_database WHERE datname='{settings.POSTGRES_DB}'"))
                if not res.fetchone():
                    conn.execute(sa.text(f"CREATE DATABASE {settings.POSTGRES_DB}"))
                    print(f"   ➕ [Database] สร้างฐานข้อมูล '{settings.POSTGRES_DB}' ในระบบหลักสำเร็จ")
        except Exception as db_err:
            print(f"   ⚠️ [Database Check] ข้ามขั้นตอนสร้างฐานข้อมูล (อาจถูกสร้างไว้แล้ว): {db_err}")
        finally:
            temp_engine.dispose()

        # 1. เปิดใช้ extension pgvector ก่อนสร้างตาราง (สำคัญมาก!)
        with engine.connect() as conn:
            conn.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector;"))
            conn.commit()
            print("   ✅ Extension 'pgvector' พร้อมใช้งาน")
        
        # 2. นำเข้า models เพื่อให้ SQLModel รับรู้รายละเอียดของตารางทั้งหมด
        from app.models.db_models import ChatSession, ChatMessage
        
        # 3. สร้างตารางทั้งหมดที่ประกาศไว้ในระบบ
        SQLModel.metadata.create_all(engine)
        print("✅ [Database] สร้างตารางสำเร็จและ PostgreSQL พร้อมใช้งานแล้ว!")

        
    except Exception as e:
        print(f"❌ [Database Init Error] ไม่สามารถเริ่มต้นฐานข้อมูลได้: {str(e)}")
        raise e
