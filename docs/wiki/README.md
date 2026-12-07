# docs/wiki — 위키 원본

GitHub 위키(https://github.com/chlendyd7/ai-office/wiki)에 올릴 페이지의 **원본**이다. 위키는 코드와 별도 저장소(`ai-office.wiki.git`)라 변경 이력·리뷰가 따로 놀기 때문에, 여기서 쓰고 커밋한 뒤 위키로 복사한다.

- 이 `README.md`는 위키로 복사하지 않는다 (위키의 첫 페이지는 `Home.md`).
- 페이지 이름 = 파일 이름. 한 고민 = 한 파일. 작성 틀은 [고민-작성법.md](고민-작성법.md).
- **공개 저장소·공개 위키**다. 내부 시스템 이름·주소·키·개인 데이터는 쓰지 않는다.

## 위키에 반영하기

```bash
git clone https://github.com/chlendyd7/ai-office.wiki.git ../ai-office.wiki   # 처음 한 번
cp docs/wiki/*.md ../ai-office.wiki/ && rm ../ai-office.wiki/README.md
cd ../ai-office.wiki && git add -A && git commit -m "위키 갱신" && git push
```

위키에서 직접 고친 내용은 여기로 가져와야 사라지지 않는다 (위키 → `docs/wiki/` 복사 후 커밋).
