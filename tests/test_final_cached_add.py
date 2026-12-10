from test_personal_foods import lane
from app import usda
import io,json
from email.message import Message

def test_remote_cached_add_contract(lane,monkeypatch):
 client,headers=lane
 cached=client.post('/api/foods/usda/cache',json={'fdc_id':123},headers=headers)
 assert cached.status_code==200
 class Reply(io.BytesIO):
  headers=Message()
 monkeypatch.setattr(usda,'urlopen',lambda *a,**k:Reply(json.dumps({'foods':[{'fdcId':123,'dataType':'Foundation','description':'Potatoes','foodNutrients':[]}]}).encode()))
 f=client.get('/api/foods/usda/search?q=potatoes').json()['foods'][0]
 assert f['saved'] and not f['personal_version']
 canonical=client.get('/api/foods/'+str(f['local_food_id'])).json()['food']
 assert canonical['protein_g']==cached.json()['food']['protein_g']
 f=canonical
 payload={'meal':'Lunch','items':[{'food_id':f['id'],'quantity':100,'unit':'g','notes':''}]}
 if f.get('review_fingerprint') is not None: payload['items'][0]['catalog_fingerprint']=f['review_fingerprint']
 response=client.post('/api/nutrition/2026-01-15/batch-review',json=payload,headers=headers)
 print('REMOTE_FIELDS',sorted(f),'BATCH_REVIEW',response.status_code,response.text)
 assert response.status_code==200,response.text

 assert response.json()['entries'][0]['protein_g']==canonical['protein_g']
 committed=client.post('/api/nutrition/2026-01-15/batch',json=payload|{'review_fingerprint':response.json()['review_fingerprint'],'idempotency_key':'canonical-cached-add'},headers=headers)
 assert committed.status_code==200,committed.text
