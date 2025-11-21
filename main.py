import io
from typing import Any, Dict, List, Optional

from fastapi import FastAPI ,Depends , status , Response , HTTPException
from sqlalchemy.orm import session
from starlette import requests
from starlette.routing import Router
from blog import models
from blog import password_hash
from blog import database
from blog.database import engine , SessionLocal
import uvicorn
from blog import models
from blog import schemas
from fastapi import APIRouter
from passlib.context import CryptContext
from blog.password_hash import Hashed_password
from blog import jwt_token
from blog import oauth2

try:
    import fitz
except ImportError:  # pragma: no cover
    fitz = None


app =FastAPI()


def _preferred_text(source: Dict[str, Any], *keys: str) -> str:
    for key in keys:
        if key in source and source[key] is not None:
            value = str(source[key]).strip()
            if value:
                return value
    return ""


def _preferred_index(source: Dict[str, Any], *keys: str) -> Optional[int]:
    for key in keys:
        if key not in source:
            continue
        try:
            return int(source[key])
        except (TypeError, ValueError):
            continue
    return None


def _build_index_diff_map(diff_info: List[Dict[str, Any]], original: bool) -> Dict[int, Dict[str, Any]]:
    index_to_diff: Dict[int, Dict[str, Any]] = {}

    for diff in diff_info:
        diff_type = diff.get("type")
        if not diff_type:
            continue

        if original:
            if diff_type == "deleted":
                idx = _preferred_index(diff, "index", "Index")
                if idx is None:
                    continue
                text = _preferred_text(diff, "original", "text", "text_old")
                comment = f"Deleted: {text}" if text else "Deleted content"
                index_to_diff[idx] = {
                    "type": "deleted",
                    "expected_text": text,
                    "comment": comment,
                }
            elif diff_type == "replaced":
                idx = _preferred_index(diff, "index_old", "indexOld", "IndexOld")
                if idx is None:
                    continue
                text_old = _preferred_text(diff, "original_old", "text_old")
                text_new = _preferred_text(diff, "original_new", "text_new")
                comment = "Modified content"
                if text_old or text_new:
                    comment = f"Modified: {text_old} -> {text_new}".strip()
                index_to_diff[idx] = {
                    "type": "modified_old",
                    "expected_text": text_old,
                    "comment": comment,
                }
        else:
            if diff_type == "added":
                idx = _preferred_index(diff, "index", "Index")
                if idx is None:
                    continue
                text = _preferred_text(diff, "original", "text", "text_new")
                comment = f"Added: {text}" if text else "Added content"
                index_to_diff[idx] = {
                    "type": "added",
                    "expected_text": text,
                    "comment": comment,
                }
            elif diff_type == "replaced":
                idx = _preferred_index(diff, "index_new", "indexNew", "IndexNew")
                if idx is None:
                    continue
                text_old = _preferred_text(diff, "original_old", "text_old")
                text_new = _preferred_text(diff, "original_new", "text_new")
                comment = "Modified content"
                if text_old or text_new:
                    comment = f"Modified: {text_old} -> {text_new}".strip()
                index_to_diff[idx] = {
                    "type": "modified_new",
                    "expected_text": text_new,
                    "comment": comment,
                }

    return index_to_diff


def _extract_rect(word: Dict[str, Any]):
    if fitz is None:
        return None

    bbox = word.get("bbox")
    coords = None

    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        coords = bbox
    elif isinstance(bbox, dict):
        coords = (
            bbox.get("x0", bbox.get("left")),
            bbox.get("y0", bbox.get("top")),
            bbox.get("x1", bbox.get("right")),
            bbox.get("y1", bbox.get("bottom")),
        )
    else:
        coords = (
            word.get("x0") or word.get("left"),
            word.get("top") or word.get("y0"),
            word.get("x1") or word.get("right"),
            word.get("bottom") or word.get("y1"),
        )

    if not coords or any(coord is None for coord in coords):
        return None

    try:
        x0, y0, x1, y1 = [float(value) for value in coords]
    except (TypeError, ValueError):
        return None

    if x0 == x1 or y0 == y1:
        return None

    return fitz.Rect(x0, y0, x1, y1)


def _word_matches(word: Dict[str, Any], diff_entry: Dict[str, Any]) -> bool:
    expected = diff_entry.get("expected_text")
    if not expected:
        return False

    text = str(word.get("text", "")).strip()
    return bool(text) and text == expected


def _annotate_rect(page, rect, comment: str):
    note = comment or "Change"
    highlight = page.add_highlight_annot(rect)
    highlight.set_info(info={"content": note})
    highlight.update()

    anchor = rect.br
    text_annot = page.add_text_annot(anchor, note, icon="Comment")
    text_annot.update()


def _apply_highlights(doc, words_pages: List[List[Dict[str, Any]]], index_to_diff: Dict[int, Dict[str, Any]]) -> bool:
    if not index_to_diff:
        return False

    total_pages = min(len(words_pages), doc.page_count)
    global_index = 0
    changes_made = False

    for page_number in range(total_pages):
        page = doc[page_number]
        for word in words_pages[page_number]:
            if not isinstance(word, dict):
                continue

            idx = word.get("index")
            if idx is None:
                idx = global_index
                global_index += 1
            else:
                try:
                    idx = int(idx)
                except (TypeError, ValueError):
                    continue
                global_index = max(global_index, idx + 1)

            diff_entry = index_to_diff.get(idx)
            if not diff_entry:
                continue

            if not _word_matches(word, diff_entry):
                continue

            rect = _extract_rect(word)
            if rect is None:
                continue

            _annotate_rect(page, rect, diff_entry.get("comment", "Change"))
            changes_made = True

    return changes_made


def highlight_in_pdf(pdf_bytes: bytes, words_pages: List[List[Dict[str, Any]]], diff_info: List[Dict[str, Any]], original: bool) -> bytes:
    """
    Highlight textual differences in a PDF document and attach annotations.

    Args:
        pdf_bytes: Raw bytes of the PDF to annotate.
        words_pages: Words extracted per page, including bounding boxes and indices.
        diff_info: Structured diff metadata describing additions, deletions, and replacements.
        original: When True, highlight deletions/old text; when False highlight additions/new text.

    Returns:
        Bytes of the annotated PDF. If no annotations are applied, the original bytes are returned.
    """
    if fitz is None:
        raise RuntimeError("PyMuPDF is required to highlight PDFs.")

    if not pdf_bytes or not diff_info or not words_pages:
        return pdf_bytes

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        index_to_diff = _build_index_diff_map(diff_info, original)
        if not index_to_diff:
            return pdf_bytes

        has_changes = _apply_highlights(doc, words_pages, index_to_diff)
        if not has_changes:
            return pdf_bytes

        buffer = io.BytesIO()
        doc.save(buffer, garbage=4, deflate=True)
        return buffer.getvalue()
    finally:
        doc.close()


models.Base.metadata.create_all(engine)




get_db = database.get_db






###############login#############

@app.post('/login' ,tags=['authentication'])
def login(request:schemas.Login ,db:session = Depends(get_db)):
    qinst = session.query(models.User).filter_by(models.User.email ==request.username)
   
    if not qinst:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,msg=f"user not found")
    if not Hashed_password.verify(request.password ,qinst.password ):
         raise HTTPException(status_code=status.HTTP_404_NOT_FOUND ,msg=f"plz enter correct password")

    access_token = jwt_token.create_access_token(data={"sub": qinst.email})
    return {"access_token": access_token, "token_type": "bearer"}






 

#### UPDATE()#########

@app.put('/CorpusBlog{id}',tags=['corpusvision_blogs'])
def update(id ,request:schemas.BlogBase ,db:session = Depends(get_db),current_user: schemas.User = Depends(oauth2.get_current_user)):
    blogs = db.query(models.Blogmodel).filter(models.Blogmodel.id==id)
    if not blogs.first():
       raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    blogs.update({'title': request.title, 'blog_name': request.blog_name , 'comment':request.comment})
    db.commit()
    return 'Resoucre updated successfully'


######CREATE()#########

@app.post('/CorpusBlog' ,status_code=status.HTTP_201_CREATED ,tags=['corpusvision_blogs'])
def create(request:schemas.BlogBase , db: session = Depends(get_db)):
    new_blog = models.Blogmodel(title = request.title , blog_name = request.blog_name , comment = request.comment) # nme=reuest.nme
    db.add(new_blog)
    db.commit()
    db.refresh(new_blog)
    return new_blog 


#########GET()##########

@app.get('/CorpusBlog',tags=['corpusvision_blogs'])
def allblogs(db: session = Depends(get_db)):
    blogs = db.query(models.Blogmodel).all()  
    return blogs



########GET BLOG BY ID ############

@app.get('/CorpusBlog/{id}' ,status_code= 200,tags=['corpusvision_blogs'])
def Blogs_by_id(id,response :Response ,db:session = Depends(get_db)):
    blogs = db.query(models.Blogmodel).filter(models.Blogmodel.id ==id).first() 
    if not blogs:
        raise HTTPException(status.HTTP_404_NOT_FOUND ,msg=f"provided id{id} doesnot exist")   
    return blogs 



##########DELETE BY ID ########

@app.delete('/CorpusBlog/{id}', status_code= status.HTTP_204_NO_CONTENT ,tags=['corpusvision_blogs'])
def destroy(id , db:session = Depends(get_db),current_user: schemas.User = Depends(oauth2.get_current_user)):
    blog =  db.query(models.Blogmodel).filter(models.Blogmodel.id == id).delete(synchronize_session = False)
    db.commit()
    return 'done'




########## User ##############

@app.post('/corpus/user',status_code=status.HTTP_201_CREATED ,tags=['user'])
def create(request: schemas.User,db:session = Depends(get_db)):
    user = models.User(username=request.username , name=request.name,email=request.email,password=Hashed_password.bcrypt(request.password))
    db.add(user)
    db.commit()
    db.refresh(user)
    return user

######### To get User by id ###########

@app.get('/corpus/user{id}', response_model=schemas.Get_User_by_id,tags=['user'])
def getuser(id:int,db:session = Depends(get_db)):
    user =db.query(models.User).filter(models.User.id ==id).first() 
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND ,msg='plz provide valide id user not found with this id {id}') 
    return user
    


















    

if __name__ == '__main__':
    uvicorn.run(app,host='127.0.0.1', port=8000)



