import os
import pickle
import asyncio
from llama_index.core import Settings, StorageContext
from llama_index.embeddings.huggingface import HuggingFaceEmbedding
from llama_index.vector_stores.postgres import PGVectorStore
from llama_index.retrievers.bm25 import BM25Retriever
from pythainlp.tokenize import word_tokenize
from app.config import settings


def thai_tokenizer(text: str):
    """Custom tokenizer สำหรับภาษาไทย เพื่อใช้ใน BM25"""
    return word_tokenize(text, engine="newmm")


class VectorStoreManager:
    """Service สำหรับจัดการ PostgreSQL pgvector (ทดแทน ChromaDB)"""

    def __init__(self):
        self.embedding_model = None
        
        # In-memory store for BM25 Retrievers
        self.bm25_retrievers = {}
        self.bm25_nodes = {}
        
        # ย้ายจากโฟลเดอร์โครม่าเดิม มาตั้งค่าเก็บเฉพาะ BM25 Cache ในเวิร์กสเปซ
        self.bm25_persist_dir = os.path.join("vector_cache", "bm25")
        os.makedirs(self.bm25_persist_dir, exist_ok=True)
        
        self._initialize_embedding()

    def _initialize_embedding(self):
        """โหลด Embedding Model"""
        print(f"🧠 กำลังโหลด Embedding Model: {settings.EMBEDDING_MODEL}")
        self.embedding_model = HuggingFaceEmbedding(
            model_name=settings.EMBEDDING_MODEL
        )
        Settings.embed_model = self.embedding_model
        print("✅ Embedding Model พร้อมใช้งาน")

    def get_session_storage(self, session_id: str, for_sync: bool = False) -> StorageContext:
        """
        สร้าง Storage Context สำหรับ session นั้นๆ โดยชี้ไปที่ pgvector บน PostgreSQL

        Args:
            session_id: Session ID ที่ต้องการสร้างตารางเวกเตอร์
            for_sync: ละไว้เพื่อเข้าคู่กับโค้ดเดิม

        Returns:
            StorageContext ที่เชื่อม pgvector พร้อมใช้งาน
        """
        # เปลี่ยนไอดีเซสชันเป็นชื่อตารางฐานข้อมูลที่ถูกต้องตามกฎระเบียบของ SQL
        table_name = f"embeddings_{session_id.lower().replace('-', '_')}"
        print(f"📦 [VectorStore] สร้างเวกเตอร์สำหรับเซสชัน: {session_id}")
        print(f"   ตารางจัดเก็บ: {table_name}")

        # สร้าง LlamaIndex PGVectorStore เชื่อมต่อกับคอนเทนเนอร์ฐานข้อมูล
        vector_store = PGVectorStore.from_params(
            host=settings.POSTGRES_HOST,
            port=settings.POSTGRES_PORT,
            database=settings.POSTGRES_DB,
            user=settings.POSTGRES_USER,
            password=settings.POSTGRES_PASSWORD,
            table_name=table_name,
            embed_dim=1024,  # BAAI/bge-m3 มีมิติขนาดเวกเตอร์เท่ากับ 1024 (คงที่)
            hybrid_search=False  # เราแยกไปทำ BM25 ระดับสูงแบบผสมเอง
        )

        print(f"✅ [VectorStore] เชื่อมโยง pgvector สำเร็จ")
        return StorageContext.from_defaults(vector_store=vector_store)

    def save_bm25_retriever(self, session_id: str, retriever: BM25Retriever):
        """บันทึก BM25 Retriever สำหรับ session นั้น"""
        self.bm25_retrievers[session_id] = retriever
        persist_path = os.path.join(self.bm25_persist_dir, f"bm25_{session_id}.pkl")
        try:
            if hasattr(retriever, 'persist'):
                retriever.persist(persist_path)
            else:
                with open(persist_path, 'wb') as f:
                    pickle.dump(retriever, f)
            print(f"💾 [BM25] บันทึก BM25 index ล่าสุดของ session {session_id} เรียบร้อย")
        except Exception as e:
            print(f"⚠️ [BM25] ไม่สามารถบันทึกเป็นไฟล์ได้ แต่เก็บไว้ใน RAM สำเร็จ: {e}")

    def _save_bm25_nodes(self, session_id: str, nodes):
        persist_path = os.path.join(self.bm25_persist_dir, f"bm25_nodes_{session_id}.pkl")
        with open(persist_path, "wb") as f:
            pickle.dump(nodes, f)

    def _load_bm25_nodes(self, session_id: str):
        if session_id in self.bm25_nodes:
            return self.bm25_nodes[session_id]

        persist_path = os.path.join(self.bm25_persist_dir, f"bm25_nodes_{session_id}.pkl")
        if not os.path.exists(persist_path):
            return []

        try:
            with open(persist_path, "rb") as f:
                nodes = pickle.load(f)
            self.bm25_nodes[session_id] = nodes
            return nodes
        except Exception as e:
            print(f"⚠️ [BM25] โหลด bm25 nodes ไม่สำเร็จ: {e}")
            return []

    def extend_bm25_nodes(self, session_id: str, new_nodes):
        """
        รวม nodes เดิม + ใหม่ แล้วสร้าง BM25 retriever ใหม่
        เพื่อให้ค้นได้ทั้งไฟล์ PDF และข้อมูลเว็บที่ import เพิ่มเข้ามา
        """
        if not new_nodes:
            return

        old_nodes = self._load_bm25_nodes(session_id)
        merged_nodes = [*old_nodes, *new_nodes]
        self.bm25_nodes[session_id] = merged_nodes
        self._save_bm25_nodes(session_id, merged_nodes)

        bm25_retriever = BM25Retriever.from_defaults(
            nodes=merged_nodes,
            similarity_top_k=2,
            tokenizer=thai_tokenizer,
        )
        self.save_bm25_retriever(session_id, bm25_retriever)

    def get_bm25_retriever(self, session_id: str):
        """ดึง BM25 Retriever สำหรับ session"""
        if session_id in self.bm25_retrievers:
            return self.bm25_retrievers[session_id]
            
        # Try loading from disk
        persist_path = os.path.join(self.bm25_persist_dir, f"bm25_{session_id}.pkl")
        if os.path.exists(persist_path):
            try:
                if os.path.isdir(persist_path):
                    from llama_index.retrievers.bm25 import BM25Retriever
                    retriever = BM25Retriever.from_persist_dir(persist_path)
                else:
                    with open(persist_path, 'rb') as f:
                        retriever = pickle.load(f)
                    
                if hasattr(retriever, 'tokenizer'):
                    retriever.tokenizer = thai_tokenizer
                
                self.bm25_retrievers[session_id] = retriever
                print(f"📂 [BM25] โหลด BM25 index ของ session {session_id} จากพาธสำเร็จ")
                return retriever
            except Exception as e:
                print(f"⚠️ [BM25] ไม่สามารถโหลด BM25 จากไฟล์ได้: {e}")
                
        return None

    def close(self):
        """ปิดการเชื่อมต่อหรือเคลียร์ทรัพยากร"""
        print("🔌 [VectorStore] เคลียร์ทรัพยากรเรียบร้อย")
        self.bm25_retrievers.clear()
        self.bm25_nodes.clear()


# Singleton instance
vector_store_manager = VectorStoreManager()
# Alias for backwards compatibility
vector_store_service = vector_store_manager
