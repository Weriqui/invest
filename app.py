from flask import Flask, render_template, request, jsonify, send_file
from flask_cors import CORS
import os
import json
import re
from datetime import datetime
import uuid
from pipedrive.client import Client
#from villela_drive import create_villela_drive_manager
from werkzeug.utils import secure_filename
import hashlib
import requests
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
from typing import Dict, List, Optional, Any

app = Flask(__name__)
CORS(app)

# Configurações
app.config['SECRET_KEY'] = 'villela-resumo-vendas-2025'
app.config['UPLOAD_FOLDER'] = 'uploads'
app.config['MAX_CONTENT_LENGTH'] = 64 * 1024 * 1024  # 64MB max upload size (final PDF + anexos)

# Configuração do Pipedrive
PIPEDRIVE_CLIENT = Client(domain='https://grupovillela2.pipedrive.com/')
PIPEDRIVE_CLIENT.set_api_token('049fc9691e98bcb47e9815bc5c54be0486c289de')

# Chave do campo customizado que deve receber o link do resumo do negócio
SUMMARY_LINK_FIELD_KEY = 'ca679a0e3eeb1cc461bb2a539b2f2ca5fb591639'

# Criar diretório de uploads se não existir
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs('data', exist_ok=True)
ALLOWED_EXTENSIONS = {'pdf', 'png', 'jpg', 'jpeg', 'gif', 'bmp', 'tiff'}
MAX_FILE_SIZE = 10 * 1024 * 1024

# Inicializar gerenciador do Google Drive
try:
#    drive_manager = create_villela_drive_manager()
    print("✅ Google Drive Manager inicializado com sucesso")
except Exception as e:
    print(f"⚠️ Erro ao inicializar Google Drive Manager: {e}")
    drive_manager = None

def allowed_file(filename):
    """Verifica se o arquivo é PDF ou imagem"""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def get_content_type(filename):
    """Retorna o content-type baseado na extensão do arquivo"""
    ext = filename.rsplit('.', 1)[1].lower() if '.' in filename else ''
    content_types = {
        'pdf': 'application/pdf',
        'png': 'image/png',
        'jpg': 'image/jpeg',
        'jpeg': 'image/jpeg',
        'gif': 'image/gif',
        'bmp': 'image/bmp',
        'tiff': 'image/tiff'
    }
    return content_types.get(ext, 'application/octet-stream')

@app.route('/', methods=['GET'])
def index():
    return render_template('index.html')

@app.route('/api/pipedrive/add-note', methods=['POST'])
def add_note():
    """Atualiza campo custom com link do resumo e adiciona nota em um negócio.

    Espera JSON:
      - deal_id (obrigatório)
      - content (HTML da nota)
      - summary_link (opcional) -> se não vier, será tentado extrair o primeiro href do content.
    """
    try:
        payload = request.json or {}
        deal_id = payload.get('deal_id')
        content = payload.get('content', '')
        summary_link = payload.get('summary_link', '')

        if not deal_id:
            return jsonify({'success': False, 'message': 'deal_id obrigatório'}), 400

        # Se não veio explicitamente, tenta extrair primeiro link do HTML
        if not summary_link and content:
            match = re.search(r'href=["\'](.*?)["\']', content)
            if match:
                summary_link = match.group(1)

        field_update_result = None
        field_update_success = False
        field_update_message = 'Nenhum link de resumo fornecido ou encontrado'

        # Atualizar campo custom somente se tivermos um link
        if summary_link:
            try:
                update_resp = PIPEDRIVE_CLIENT.deals.update_deal(int(deal_id), {
                    SUMMARY_LINK_FIELD_KEY: summary_link
                })
                field_update_result = update_resp
                if isinstance(update_resp, dict) and update_resp.get('success'):
                    field_update_success = True
                    field_update_message = 'Campo atualizado com sucesso'
                else:
                    field_update_message = 'Falha ao atualizar campo do negócio'
            except Exception as ue:
                field_update_message = f'Erro ao atualizar campo: {ue}'

        # Prosseguir criando a nota independentemente do sucesso do update
        note_resp = PIPEDRIVE_CLIENT.notes.create_note({
            'deal_id': int(deal_id),
            'content': content,
            'pinned_to_deal_flag': True
        })

        note_success = note_resp.get('success') if isinstance(note_resp, dict) else False

        response_payload = {
            'success': note_success,
            'note_success': note_success,
            'field_update_success': field_update_success,
            'field_update_message': field_update_message,
            'summary_link_used': summary_link or None
        }

        if note_success:
            response_payload['note'] = note_resp.get('data')
            return jsonify(response_payload), 200
        else:
            response_payload['message'] = 'Falha ao criar nota'
            return jsonify(response_payload), 500
    except Exception as e:
        return jsonify({'success': False, 'message': f'Erro ao processar requisição: {str(e)}'}), 500



class PipedriveIntegration:
    """
    Classe responsável por processar dados do formulário e criar entidades no Pipedrive
    (pessoas, organização e negócio) com prevenção de duplicatas.
    """
    
    def __init__(self, pipedrive_client: Client):
        self.client = pipedrive_client
        
    def create_person(self, person_data: Dict[str, Any]) -> Optional[int]:
        """
        Cria uma pessoa no Pipedrive ou retorna ID se já existir.
        
        Args:
            person_data: Dicionário com dados da pessoa
            
        Returns:
            ID da pessoa criada ou encontrada, None se erro
        """
        try:
            # Busca por pessoa existente usando nome e email
            name = person_data.get('name', '').strip()
            email = person_data.get('email', [])
            
            if not name:
                print(f"Nome não fornecido para pessoa: {person_data}")
                return None
                
            # Normaliza email para busca
            email_search = email[0] if isinstance(email, list) and email else email if email else ""
            
            # Busca pessoas existentes
            search_results = self.client.persons.search_persons(
                {"term":name}
            )
            
            # Verifica se encontrou pessoa existente
            if search_results.get('success') and search_results.get('data').get('items'):
                for person in search_results['data']['items']:
                    # Compara nome e email para confirmar duplicata
                    if person.get('name', '').lower() == name.lower():
                        person_emails = person.get('email', [])
                        if email_search:
                            for p_email in person_emails:
                                if p_email.get('value', '').lower() == email_search.lower():
                                    print(f"Pessoa encontrada: {person['name']} (ID: {person['id']})")
                                    return person['id']
                        else:
                            # Se não há email para comparar, considera apenas o nome
                            print(f"Pessoa encontrada por nome: {person['name']} (ID: {person['id']})")
                            return person['id']
            
            # Cria nova pessoa se não encontrou duplicata
            new_person_data = {
                'name': name
            }
            
            # Adiciona email se fornecido
            if email_search:
                new_person_data['email'] = [email_search]
                
            # Adiciona telefone se fornecido
            phone = person_data.get('phone')
            if phone:
                new_person_data['phone'] = [phone]
                
            # Adiciona campos customizados
            for key, value in person_data.items():
                if key not in ['name', 'email', 'phone'] and value:
                    new_person_data[key] = value
                    
            result = self.client.persons.create_person(new_person_data)
            
            if result.get('success') and result.get('data'):
                person_id = result['data']['id']
                print(f"Nova pessoa criada: {name} (ID: {person_id})")
                return person_id
            else:
                print(f"Erro ao criar pessoa: {result}")
                return None
                
        except Exception as e:
            print(f"Erro ao processar pessoa {person_data.get('name', 'N/A')}: {str(e)}")
            return None
    
    def create_organization(self, org_data: Dict[str, Any]) -> Optional[int]:
        """
        Cria uma organização no Pipedrive ou retorna ID se já existir.
        
        Args:
            org_data: Dicionário com dados da organização
            
        Returns:
            ID da organização criada ou encontrada, None se erro
        """
        try:
            org_name = org_data.get('name', '').strip()
            org_cnpj = org_data.get('4daa1b6c62aed06a231760fd907b1ce912165346', '').strip()
            
            if not org_name:
                print("Nome da organização não fornecido")
                return None

            if not org_cnpj:
                print("CNPJ da organização não fornecido")
                return None

            # Busca organização existente
            search_results = self.client.organizations.search_organizations({"term":org_cnpj})

            if search_results.get('success') and search_results.get('data').get('items'):
                for org in search_results['data'].get('items', []):
                    if org.get('4daa1b6c62aed06a231760fd907b1ce912165346', '').lower() == org_cnpj.lower():
                        print(f"Organização encontrada: {org['name']} (ID: {org['id']})")
                        return org['id']
            
            # Cria nova organização
            new_org_data = {
                'name': org_name
            }
            
            # Adiciona campos customizados
            for key, value in org_data.items():
                if key != 'name' and value:
                    if key == '5726324b1461e2b20e2877995d00b18758a6889e' and value:
                        value_float =  float(re.sub(r"[^0-9,\.]", "", value).replace(".", "").replace(",", "."))
                        new_org_data[key] = value_float
                        continue
                    new_org_data[key] = value
                    
            result = self.client.organizations.create_organization(new_org_data)
            if result.get('success') and result.get('data'):
                org_id = result['data']['id']
                print(f"Nova organização criada: {org_name} (ID: {org_id})")
                return org_id
            else:
                print(f"Erro ao criar organização: {result}")
                return None
                
        except Exception as e:
            print(f"Erro ao processar organização: {str(e)}")
            return None
    
    def create_deal(self, deal_data: Dict[str, Any], person_id: int, org_id: Optional[int] = None) -> Optional[int]:
        """
        Cria um negócio no Pipedrive.
        
        Args:
            deal_data: Dicionário com dados do negócio
            person_id: ID da pessoa principal do negócio
            org_id: ID da organização (opcional)
            
        Returns:
            ID do negócio criado, None se erro
        """
        try:
            title = deal_data.get('title', 'Novo Negócio')
            print(deal_data)
            
            new_deal_data = {
                'title': title,
                'person_id': person_id,
                'status': 'open',
                'pipeline_id': 9,
                'stage_id': 108,
                'e9eb2f9a4ca2bfb8b46635375529125a8e12ce4c': int(deal_data.get('e9eb2f9a4ca2bfb8b46635375529125a8e12ce4c')),
                '2bf436cfdc6d90799b014135617855fb701fff52': int(deal_data.get('2bf436cfdc6d90799b014135617855fb701fff52')),
                '8b9c291db06de2b6097467549c948ba914f3b974': int(deal_data.get('8b9c291db06de2b6097467549c948ba914f3b974')),
                '9cc2abc988e0d228d4ba2262bfbbc7aa43a2fae0': int(deal_data.get('9cc2abc988e0d228d4ba2262bfbbc7aa43a2fae0')),
            }
            
            # Adiciona organização se fornecida
            if org_id:
                new_deal_data['org_id'] = org_id
                
            # Adiciona campos customizados
            for key, value in deal_data.items():
                if key not in ['title', 'person_id', 'org_id','codigo_assessor','observacoes'] and value:
                    new_deal_data[key] = value
                    
            result = self.client.deals.create_deal(new_deal_data)
            
            if result.get('success') and result.get('data'):
                deal_id = result['data']['id']
                print(f"Novo negócio criado: {title} (ID: {deal_id})")
                return deal_id
            else:
                print(f"Erro ao criar negócio: {result}")
                return None
                
        except Exception as e:
            print(f"Erro ao criar negócio: {str(e)}")
            return None

    def attach_file_to_deal(self, deal_id: int, file_path: str, original_filename: str, field_name: str, company_name: str) -> bool:
        """
        Anexa um arquivo ao negócio no Pipedrive.
        
        Args:
            deal_id: ID do negócio
            file_path: Caminho do arquivo no servidor
            original_filename: Nome original do arquivo
            field_name: Nome do campo do documento
            company_name: Nome da empresa para renomear o arquivo
            
        Returns:
            True se sucesso, False se erro
        """
        try:
            # Gerar nome do arquivo formatado
            file_extension = original_filename.rsplit('.', 1)[1] if '.' in original_filename else 'pdf'
            new_filename = f"{company_name} - {field_name}.{file_extension}"
            
            # URL da API do Pipedrive para upload de arquivos
            url = f"https://grupovillela2.pipedrive.com/v1/files?api_token=049fc9691e98bcb47e9815bc5c54be0486c289de"
            
            # Dados do formulário
            payload = {
                "deal_id": str(deal_id)
            }
            
            # Determinar content-type
            content_type = get_content_type(original_filename)
            
            # Fazer upload do arquivo
            with open(file_path, "rb") as f:
                files = {
                    "file": (new_filename, f, content_type)
                }
                
                headers = {
                    "Accept": "application/json"
                }
                
                response = requests.post(url, headers=headers, data=payload, files=files)
                
                # Códigos de sucesso HTTP: 200 (OK) e 201 (Created)
                if response.status_code in [200, 201]:
                    result = response.json()
                    if result.get('success'):
                        print(f"Arquivo anexado com sucesso: {new_filename} ao negócio {deal_id}")
                        return True
                    else:
                        print(f"Erro na resposta da API: {result}")
                        return False
                else:
                    print(f"Erro HTTP ao anexar arquivo: {response.status_code} - {response.text}")
                    return False
                    
        except Exception as e:
            print(f"Erro ao anexar arquivo ao negócio {deal_id}: {str(e)}")
            return False

    def process_attachments(self, deal_id: int, files: Dict, company_name: str) -> List[Dict[str, Any]]:
        """
        Processa todos os arquivos anexados e os vincula ao negócio.
        
        Args:
            deal_id: ID do negócio
            files: Dicionário com arquivos enviados
            company_name: Nome da empresa para nomenclatura dos arquivos
            
        Returns:
            Lista com resultados dos uploads
        """
        attachment_results = []
        
        # Mapeamento de campos de documento
        document_fields = {
            'contrato-social': 'Contrato Social',
            'doc-representantes': 'Documentos dos Representantes Legais', 
            'doc-masters': 'Documentos dos Usuários Master'
        }
        
        for field_name, file in files.items():
            if file and file.filename:
                # Verificar se é arquivo válido
                if not allowed_file(file.filename):
                    attachment_results.append({
                        'field': field_name,
                        'filename': file.filename,
                        'success': False,
                        'error': 'Tipo de arquivo não permitido'
                    })
                    continue
                
                # Verificar tamanho do arquivo
                file.seek(0, 2)  # Vai para o final do arquivo
                file_size = file.tell()
                file.seek(0)  # Volta para o início
                
                if file_size > MAX_FILE_SIZE:
                    attachment_results.append({
                        'field': field_name,
                        'filename': file.filename,
                        'success': False,
                        'error': 'Arquivo muito grande (máximo 10MB)'
                    })
                    continue
                
                try:
                    # Salvar arquivo temporariamente
                    filename = secure_filename(file.filename)
                    temp_filepath = os.path.join(app.config['UPLOAD_FOLDER'], f"temp_{uuid.uuid4().hex}_{filename}")
                    file.save(temp_filepath)
                    
                    # Obter nome do campo formatado
                    field_display_name = document_fields.get(field_name, field_name.replace('-', ' ').title())
                    
                    # Anexar ao negócio
                    success = self.attach_file_to_deal(
                        deal_id=deal_id,
                        file_path=temp_filepath,
                        original_filename=file.filename,
                        field_name=field_display_name,
                        company_name=company_name
                    )
                    
                    attachment_results.append({
                        'field': field_name,
                        'filename': file.filename,
                        'success': success,
                        'display_name': field_display_name
                    })
                    
                    # Remover arquivo temporário
                    try:
                        os.remove(temp_filepath)
                    except Exception as cleanup_error:
                        print(f"Erro ao remover arquivo temporário: {cleanup_error}")
                    
                except Exception as e:
                    attachment_results.append({
                        'field': field_name,
                        'filename': file.filename,
                        'success': False,
                        'error': str(e)
                    })
        
        return attachment_results

    def create_deal_notes(self, deal_id: int, form_data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Cria notas no negócio com observações adicionais e código do assessor.
        
        Args:
            deal_id: ID do negócio
            form_data: Dados do formulário com observações e código do assessor
            
        Returns:
            Lista com resultados da criação das notas
        """
        notes_results = []
        
        try:
            # 1. Criar nota com observações adicionais (se houver)
            observacoes = form_data.get('observacoes', '').strip()
            if observacoes:
                note_content = f"""
                <h3>📝 Observações Adicionais do Cliente</h3>
                <div style="background-color: #f8f9fa; padding: 15px; border-left: 4px solid #007bff; margin: 10px 0;">
                    <p><strong>Informações complementares fornecidas pelo cliente:</strong></p>
                    <p style="margin: 10px 0; line-height: 1.5;">{observacoes}</p>
                </div>
                <hr>
                <p><small><em>Nota criada automaticamente durante o processo de cadastro - {datetime.now().strftime('%d/%m/%Y às %H:%M')}</em></small></p>
                """
                
                note_response = self.client.notes.create_note({
                    'deal_id': deal_id,
                    'content': note_content,
                    'pinned_to_deal_flag': True
                })
                
                notes_results.append({
                    'type': 'observacoes',
                    'success': note_response.get('success', False),
                    'note_id': note_response.get('data', {}).get('id') if note_response.get('success') else None,
                    'content_preview': observacoes[:100] + "..." if len(observacoes) > 100 else observacoes
                })
                
                if note_response.get('success'):
                    print(f"Nota de observações criada no negócio {deal_id}")
                else:
                    print(f"Erro ao criar nota de observações: {note_response}")

            # 2. Criar nota com código do assessor (se houver)
            codigo_assessor = form_data.get('codigo-assessor', '').strip()
            if codigo_assessor:
                note_content = f"""
                <h3>👤 Assessor de Investimentos</h3>
                <div style="background-color: #e8f5e8; padding: 15px; border-left: 4px solid #28a745; margin: 10px 0;">
                    <p><strong>Cliente possui assessor de investimentos</strong></p>
                    <p><strong>Código/Número do Assessor:</strong> <span style="background-color: #28a745; color: white; padding: 3px 8px; border-radius: 4px; font-weight: bold;">{codigo_assessor}</span></p>
                </div>
                <div style="background-color: #fff3cd; padding: 10px; border: 1px solid #ffeaa7; border-radius: 4px; margin: 10px 0;">
                    <p><strong>⚠️ Importante:</strong> Cliente já possui relacionamento com assessor. Verificar protocolo de atendimento antes de prosseguir.</p>
                </div>
                <hr>
                <p><small><em>Nota criada automaticamente durante o processo de cadastro - {datetime.now().strftime('%d/%m/%Y às %H:%M')}</em></small></p>
                """
                
                note_response = self.client.notes.create_note({
                    'deal_id': deal_id,
                    'content': note_content,
                    'pinned_to_deal_flag': True
                })
                
                notes_results.append({
                    'type': 'assessor',
                    'success': note_response.get('success', False),
                    'note_id': note_response.get('data', {}).get('id') if note_response.get('success') else None,
                    'assessor_code': codigo_assessor
                })
                
                if note_response.get('success'):
                    print(f"Nota de assessor criada no negócio {deal_id} - Código: {codigo_assessor}")
                else:
                    print(f"Erro ao criar nota de assessor: {note_response}")
                    
        except Exception as e:
            print(f"Erro ao criar notas do negócio {deal_id}: {str(e)}")
            notes_results.append({
                'type': 'error',
                'success': False,
                'error': str(e)
            })
        
        return notes_results
    
    def process_form_submission(self, form_json: Dict[str, Any], files: Optional[Dict] = None) -> Dict[str, Any]:
        """
        Processa uma submissão completa do formulário e cria todas as entidades necessárias.
        
        Args:
            form_json: JSON completo do formulário
            files: Dicionário com arquivos enviados (opcional)
            
        Returns:
            Dicionário com resultados da criação
        """
        results = {
            'success': False,
            'contacts': [],
            'users': [],
            'representatives': [],
            'organization_id': None,
            'deal_id': None,
            'attachments': [],
            'notes': [],
            'errors': []
        }
        
        try:
            # 1. Processar contato principal
            main_contact_data = form_json.get('contact', {})
            main_contact_id = None
            
            if main_contact_data and main_contact_data.get('name'):
                main_contact_id = self.create_person(main_contact_data)
                if main_contact_id:
                    results['contacts'].append({
                        'name': main_contact_data.get('name'),
                        'id': main_contact_id,
                        'type': 'main_contact'
                    })
                else:
                    results['errors'].append("Erro ao criar contato principal")
            
            # 2. Processar usuários
            users_data = form_json.get('users', [])
            for i, user_data in enumerate(users_data):
                if user_data and user_data.get('name'):
                    user_id = self.create_person(user_data)
                    if user_id:
                        results['users'].append({
                            'name': user_data.get('name'),
                            'id': user_id,
                            'index': i
                        })
                    else:
                        results['errors'].append(f"Erro ao criar usuário {i+1}")
            
            # 3. Processar representantes
            representatives_data = form_json.get('representatives', [])
            for i, rep_data in enumerate(representatives_data):
                if rep_data and rep_data.get('name'):
                    rep_id = self.create_person(rep_data)
                    if rep_id:
                        results['representatives'].append({
                            'name': rep_data.get('name'),
                            'id': rep_id,
                            'index': i
                        })
                    else:
                        results['errors'].append(f"Erro ao criar representante {i+1}")
            
            # 4. Processar organização
            organization_data = form_json.get('organization', {})
            org_id = None
            
            if organization_data and organization_data.get('name'):
                org_id = self.create_organization(organization_data)
                if org_id:
                    results['organization_id'] = org_id
                else:
                    results['errors'].append("Erro ao criar organização")
            
            # 5. Criar negócio
            deal_data = form_json.get('deal', {})
            if not deal_data:
                # Criar dados básicos do negócio se não fornecidos
                deal_data = {
                    'title': organization_data.get('name', 'Nova Empresa')
                }
            else:
                deal_data["title"] = organization_data.get('name', 'Nova Empresa')
            
            # Usar contato principal ou primeiro usuário como pessoa do negócio
            deal_person_id = main_contact_id or (results['users'][0]['id'] if results['users'] else None)
            
            if deal_person_id:
                deal_id = self.create_deal(deal_data, deal_person_id, org_id)
                if deal_id:
                    results['deal_id'] = deal_id
                    
                    # 6. Processar anexos se negócio foi criado com sucesso
                    if files and deal_id:
                        company_name = organization_data.get('name', 'Empresa')
                        attachment_results = self.process_attachments(deal_id, files, company_name)
                        results['attachments'] = attachment_results
                        
                        # Contar anexos bem-sucedidos e erros
                        successful_attachments = [att for att in attachment_results if att['success']]
                        failed_attachments = [att for att in attachment_results if not att['success']]
                        
                        print(f"Anexos processados: {len(successful_attachments)} sucessos, {len(failed_attachments)} falhas")
                        
                        for failed_att in failed_attachments:
                            error_msg = f"Erro ao anexar {failed_att['filename']}: {failed_att.get('error', 'Erro desconhecido')}"
                            results['errors'].append(error_msg)

                    # 7. Criar notas com observações e código do assessor
                    if deal_id:
                        # Combinar todos os dados do formulário para buscar observações e código do assessor
                        all_form_data = {**form_json}
                        notes_results = self.create_deal_notes(deal_id, all_form_data)
                        results['notes'] = notes_results
                        
                        # Contar notas criadas
                        successful_notes = [note for note in notes_results if note['success']]
                        failed_notes = [note for note in notes_results if not note['success']]
                        
                        print(f"Notas processadas: {len(successful_notes)} sucessos, {len(failed_notes)} falhas")
                        
                        for failed_note in failed_notes:
                            error_msg = f"Erro ao criar nota {failed_note['type']}: {failed_note.get('error', 'Erro desconhecido')}"
                            results['errors'].append(error_msg)
                    
                    results['success'] = True
                else:
                    results['errors'].append("Erro ao criar negócio")
            else:
                results['errors'].append("Nenhuma pessoa válida para associar ao negócio")
            
            # Log do resultado
            print(f"Processamento do formulário concluído:")
            print(f"- Contatos: {len(results['contacts'])}")
            print(f"- Usuários: {len(results['users'])}")
            print(f"- Representantes: {len(results['representatives'])}")
            print(f"- Organização ID: {results['organization_id']}")
            print(f"- Negócio ID: {results['deal_id']}")
            print(f"- Anexos: {len(results.get('attachments', []))}")
            print(f"- Notas: {len(results.get('notes', []))}")
            print(f"- Erros: {len(results['errors'])}")
            
            return results
            
        except Exception as e:
            results['errors'].append(f"Erro geral no processamento: {str(e)}")
            print(f"Erro no processamento do formulário: {str(e)}")
            return results


@app.route('/process-form', methods=['POST'])
def process_form():
    """
    Endpoint para processar submissão do formulário e criar entidades no Pipedrive.
    Aceita tanto dados JSON quanto FormData com arquivos.
    """
    try:
        # Verificar se é uma requisição com arquivos (FormData)
        if request.files:
            # Processar FormData
            form_data_str = request.form.get('formData')
            if not form_data_str:
                return jsonify({
                    "success": False,
                    "error": "Dados do formulário não fornecidos no FormData"
                }), 400
            
            try:
                form_data = json.loads(form_data_str)
            except json.JSONDecodeError as e:
                return jsonify({
                    "success": False,
                    "error": f"JSON inválido nos dados do formulário: {str(e)}"
                }), 400
                
            # Obter arquivos enviados
            files = request.files
            
        else:
            # Processar JSON tradicional
            form_data = request.get_json()
            files = None
            
            if not form_data:
                return jsonify({
                    "success": False,
                    "error": "Dados do formulário não fornecidos"
                }), 400
        
        # Criar instância da integração
        integration = PipedriveIntegration(PIPEDRIVE_CLIENT)
        
        # Processar formulário (com ou sem arquivos)
        results = integration.process_form_submission(form_data, files)
        
        # Preparar mensagem de resposta
        if results['success']:
            message = "Formulário processado com sucesso"
            
            # Contar anexos
            if results.get('attachments'):
                successful_attachments = [att for att in results['attachments'] if att['success']]
                if successful_attachments:
                    message += f" com {len(successful_attachments)} anexo(s)"
            
            # Contar notas
            if results.get('notes'):
                successful_notes = [note for note in results['notes'] if note['success']]
                if successful_notes:
                    notes_count = len(successful_notes)
                    if "anexo(s)" in message:
                        message += f" e {notes_count} nota(s)"
                    else:
                        message += f" com {notes_count} nota(s)"
        else:
            message = "Erro no processamento"
        
        # Retornar resultados
        return jsonify({
            "success": results['success'],
            "data": results,
            "message": message
        }), 200 if results['success'] else 400
        
    except Exception as e:
        print(f"Erro no endpoint process-form: {str(e)}")
        return jsonify({
            "success": False,
            "error": f"Erro interno: {str(e)}"
        }), 500

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 10000))
    app.run(host="0.0.0.0", port=port, debug=False)